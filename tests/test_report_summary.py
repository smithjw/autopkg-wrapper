"""Tests for what ends up in the report summary, from report files to Markdown."""

import json
import plistlib
from types import SimpleNamespace

import pytest

from autopkg_wrapper.utils import report_processor as rp

REPORT = {
    "failures": [{"recipe": "Baz.download", "message": "Trust verification failed"}],
    "summary_results": {
        "jamfpackageuploader_summary_result": {
            "data_rows": [{"name": "Foo", "version": "1.0", "pkg_name": "Foo-1.0.pkg"}]
        },
        "jamfpolicyuploader_summary_result": {
            "data_rows": [{"policy": "Install Foo"}, {"category": "no name here"}]
        },
        # Another uploader, recognised by its headings
        "other_summary_result": {
            "header": ["Policy_Name", "Action"],
            "data_rows": [{"policy_name": "Update Foo", "action": "created"}],
        },
        "url_downloader_summary_result": {"data_rows": [{"download_path": "/x"}]},
    },
}


@pytest.fixture
def process(tmp_path, monkeypatch):
    """Process one report folder; returns the exit code and the output folder."""
    reports = tmp_path / "reports" / "autopkg_report-1"
    reports.mkdir(parents=True)
    (reports / "Foo.upload.jamf-2026-01-01T00-00-00.plist").write_bytes(
        plistlib.dumps(REPORT)
    )
    for name in ("AUTOPKG_JSS_URL", "AUTOPKG_CLIENT_ID", "AUTOPKG_CLIENT_SECRET"):
        monkeypatch.delenv(name, raising=False)

    def _process(**options):
        out_dir = tmp_path / "out"
        settings = {
            "zip_file": None,
            "extract_dir": str(tmp_path / "extract"),
            "reports_dir": str(tmp_path / "reports"),
            "out_dir": str(out_dir),
            "debug": False,
            "strict": False,
        }
        return rp.process_reports(**(settings | options)), out_dir

    return _process


@pytest.fixture
def jamf(monkeypatch):
    """Jamf sign-in details, and a Jamf server that knows Foo's package and policy."""
    monkeypatch.setenv("AUTOPKG_JSS_URL", "https://jamf.example.com")
    monkeypatch.setenv("AUTOPKG_CLIENT_ID", "id")
    monkeypatch.setenv("AUTOPKG_CLIENT_SECRET", "secret")
    package = SimpleNamespace(packageName="foo-1.0.PKG", id="5")
    policies = {"policies": [{"id": 3, "name": "Install Foo"}]}
    client = SimpleNamespace(
        pro_api=SimpleNamespace(get_packages_v1=lambda: [package]),
        classic_api_request=lambda *_args, **_kwargs: SimpleNamespace(
            ok=True, json=lambda: policies
        ),
    )
    monkeypatch.setattr(rp, "_jamf_client", lambda *_args: client)
    return client


class TestJobSummary:
    def test_everything_in_the_report_is_listed(self, process):
        code, out_dir = process(environment="prod", run_date="2026-01-01")

        assert code == 0
        text = (out_dir / "job_summary.md").read_text()
        assert text.startswith("# Autopkg Report Summary (prod 2026-01-01)\n")
        assert "| Recipes processed | 1 |" in text
        assert "| Policies changed | 2 |" in text
        assert "| Foo | Foo.upload.jamf | Foo-1.0.pkg | 1.0 |" in text
        assert "| Foo | Foo.upload.jamf | Install Foo |" in text
        assert "| Foo | Foo.upload.jamf | Update Foo |" in text
        assert "| Baz.download | trust |" in text

    def test_recipes_link_to_their_files(self, process, tmp_path):
        repo = tmp_path / "repo"
        repo.mkdir()
        (repo / "Foo.upload.jamf.recipe.yaml").touch()

        _, out_dir = process(
            repo_path=str(repo), repo_url="https://github.com/o/r", repo_branch="main"
        )

        link = "https://github.com/o/r/blob/main/Foo.upload.jamf.recipe.yaml"
        assert f"| [Foo]({link}) |" in (out_dir / "job_summary.md").read_text()

    def test_errors_only_fail_a_strict_run(self, process):
        assert process(strict=False)[0] == 0
        assert process(strict=True)[0] == 1

    def test_missing_zip_is_an_error(self, process, tmp_path):
        with pytest.raises(FileNotFoundError, match=r"nowhere\.zip"):
            process(zip_file=str(tmp_path / "nowhere.zip"))


class TestJamfLinks:
    def test_uploads_and_policies_link_to_jamf(self, process, jamf, caplog):
        with caplog.at_level("INFO"):
            _, out_dir = process()

        text = (out_dir / "job_summary.md").read_text()
        url = "https://jamf.example.com"
        # Jamf's own spelling of a name can differ in case
        package_page = f"{url}/view/settings/computer-management/packages/5"
        assert f"[Foo-1.0.pkg]({package_page})" in text
        assert f"[Install Foo]({url}/policies.html?id=3)" in text
        assert "Jamf links added: packages 1/1, policies 1/2" in caplog.text

    def test_debug_file_says_what_was_not_found(self, process, jamf):
        _, out_dir = process(debug=True)

        found = json.loads((out_dir / "jamf_lookup_debug.json").read_text())
        assert (found["matched_count"], found["unmatched_count"]) == (1, 0)
        assert found["policy_unmatched_names"] == ["Update Foo"]
        assert found["jamf_errors"] == []
        assert "secret" not in json.dumps(found)

    def test_summary_is_written_when_jamf_is_down(self, process, monkeypatch, jamf):
        def unreachable(*_args):
            raise ConnectionError("no route")

        monkeypatch.setattr(rp, "_jamf_client", unreachable)
        code, out_dir = process(debug=True)

        assert code == 0
        text = (out_dir / "job_summary.md").read_text()
        assert "| Foo | Foo.upload.jamf | Foo-1.0.pkg | 1.0 |" in text
        found = json.loads((out_dir / "jamf_lookup_debug.json").read_text())
        assert len(found["jamf_errors"]) == 2

    def test_refused_policy_request_is_reported(self, jamf):
        jamf.classic_api_request = lambda *_args, **_kwargs: SimpleNamespace(
            ok=False, status_code=403, text="Forbidden"
        )
        errors = []
        assert rp.build_policy_map("jamf.example.com", "i", "s", errors) == {}
        assert "403 Forbidden" in errors[0]


class TestOtherReportFiles:
    def _aggregate(self, tmp_path, name, content):
        folder = tmp_path / "autopkg_report-1"
        folder.mkdir()
        (folder / name).write_bytes(content)
        return rp.aggregate_reports(str(tmp_path))

    def test_json_report(self, tmp_path):
        report = {
            "recipes": 4,
            "uploads": [{"name": "Foo", "version": "1.0"}, "Bar", {"name": "37"}],
            "policies": ["Install Bar"],
            "errors": [{"recipe": "Baz.download", "message": "Download failed"}],
        }
        summary = self._aggregate(tmp_path, "r.json", json.dumps(report).encode())

        assert summary["recipes"] == 4
        assert summary["error_rows"] == [
            {"recipe_name": "Baz.download", "error_type": "download"}
        ]
        uploads, policies, errors = rp._aggregate_for_display(summary)
        # "37" is not an app's name, so it is only counted
        assert uploads == {"Foo": {"1.0"}, "Bar": {"-"}, "-": {"-"}}
        assert policies == {"Install Bar": {"-"}}
        assert errors["download"] == 1

    @pytest.mark.parametrize("name", ["broken.plist", "broken.json"])
    def test_unreadable_report_does_not_stop_the_rest(self, tmp_path, name):
        summary = self._aggregate(tmp_path, name, b"{not a report")
        assert summary["uploads"] == []
        assert summary["errors"] == []


@pytest.mark.parametrize(
    ("message", "category"),
    [
        ("Trust info mismatch", "trust"),
        ("codesign check failed", "signature"),
        ("curl: (22)", "download"),
        ("DNS lookup failed", "network"),
        ("403 Forbidden", "auth"),
        ("Policy not found", "jamf"),
        ("Something else", "other"),
    ],
)
def test_error_categories(message, category):
    assert rp._classify_error_simple(message) == category


class TestJamfAnswerShapes:
    @pytest.mark.parametrize(
        "answer",
        [
            ["a"],
            {"results": ["a"]},
            {"packages": ["a"]},
            SimpleNamespace(results=["a"]),
            (item for item in ["a"]),
        ],
    )
    def test_packages(self, answer):
        assert rp._coerce_jamf_items(answer) == ["a"]

    def test_unusable_packages(self):
        assert rp._coerce_jamf_items(5) == []

    @pytest.mark.parametrize(
        "data",
        [
            {"policies": [{"id": 1, "name": "A"}]},
            {"policies": {"policy": [{"id": 1, "name": "A"}]}},
            # A single policy comes without a list around it
            {"policies": {"policy": {"id": 1, "name": "A"}}},
        ],
    )
    def test_policies(self, data):
        response = SimpleNamespace(json=lambda: data)
        assert rp._extract_classic_policy_items(response) == [{"id": 1, "name": "A"}]

    @pytest.mark.parametrize("data", [["not a dict"], {"policies": "none"}])
    def test_unusable_policies(self, data):
        response = SimpleNamespace(json=lambda: data)
        assert rp._extract_classic_policy_items(response) == []
