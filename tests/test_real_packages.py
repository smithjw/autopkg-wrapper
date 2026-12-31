"""Tests that run the installed packages for real, against a web server on this machine.

The other tests swap requests, PyGithub and the Jamf SDK for stand-ins, so they would
still pass if an upgrade changed how one of those behaves. These send the wrapper's own
Slack, GitHub and Jamf calls through the real packages and check what reaches the other
end. Dependabot's upgrades merge by themselves when the tests pass, so a package that
the wrapper starts to depend on needs a test here too.
"""

import json
import ssl
import threading
from datetime import UTC, datetime, timedelta
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import ip_address
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import certifi
import jamf_pro_sdk
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from autopkg_wrapper.notifier import slack
from autopkg_wrapper.utils import git_functions as gf
from autopkg_wrapper.utils import report_processor as rp


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _answer(self):
        url = urlsplit(self.path)
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
        request = SimpleNamespace(
            method=self.command,
            path=url.path,
            query=parse_qs(url.query),
            headers=self.headers,
            body=body,
        )
        self.server.requests.append(request)

        status, data = self.server.answers.get(
            (self.command, url.path), (404, {"message": "Not Found"})
        )
        if callable(data):
            data = data(request)
        payload = data if isinstance(data, str) else json.dumps(data)
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload.encode())

    do_GET = do_POST = _answer  # noqa: N815 (http.server looks for these names)

    def log_message(self, *_args):
        pass


class Server(ThreadingHTTPServer):
    """Gives the answers it was told to, and remembers every request."""

    def __init__(self, tls=None):
        super().__init__(("127.0.0.1", 0), Handler)
        self.answers = {}
        self.requests = []
        self.url = f"http{'s' if tls else ''}://127.0.0.1:{self.server_port}"
        if tls:
            self.socket = tls.wrap_socket(self.socket, server_side=True)

    def __enter__(self):
        threading.Thread(target=self.serve_forever, args=(0.01,), daemon=True).start()
        return self

    def __exit__(self, *_args):
        self.shutdown()
        self.server_close()


@pytest.fixture(autouse=True)
def direct_connection(monkeypatch):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    for name in ("REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def server():
    with Server() as running:
        yield running


@pytest.fixture
def certificate(tmp_path):
    """A certificate for 127.0.0.1 that nothing trusts yet, with its key."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Test server")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ip_address("127.0.0.1"))]),
            critical=False,
        )
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    pem = serialization.Encoding.PEM
    cert_file = tmp_path / "cert.pem"
    key_file = tmp_path / "key.pem"
    cert_file.write_bytes(cert.public_bytes(pem))
    key_file.write_bytes(
        key.private_bytes(
            pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
    )
    return cert_file, key_file


@pytest.fixture
def https_server(certificate):
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.minimum_version = ssl.TLSVersion.TLSv1_2
    tls.load_cert_chain(*certificate)
    with Server(tls) as running:
        yield running


def _uploaded(name):
    return SimpleNamespace(
        name=name,
        identifier=name,
        verified=True,
        error=False,
        uploaded=True,
        results={},
    )


class TestSlack:
    def test_message_arrives(self, server):
        server.answers["POST", "/hook"] = (200, "ok")

        failed = slack.send_notifications([_uploaded("Café")], f"{server.url}/hook")

        assert failed == []
        (request,) = server.requests
        assert request.headers["Content-Type"] == "application/json"
        (attachment,) = json.loads(request.body)["attachments"]
        assert attachment["title"] == "Café has been uploaded to Jamf"

    def test_refused_message_is_reported(self, server, caplog):
        server.answers["POST", "/hook"] = (403, "invalid_token")

        failed = slack.send_notifications([_uploaded("Foo")], f"{server.url}/hook")

        assert failed == ["Foo"]
        assert "403" in caplog.text
        assert "invalid_token" in caplog.text

    def test_no_connection_is_reported_without_the_address(self, caplog):
        with Server() as stopped:
            address = f"{stopped.url}/secret"

        assert slack.send_notifications([_uploaded("Foo")], address) == ["Foo"]
        assert "Could not reach Slack" in caplog.text
        assert "secret" not in caplog.text


class TestHttps:
    def test_untrusted_certificate_is_refused(self, https_server):
        https_server.answers["POST", "/hook"] = (200, "ok")

        failed = slack.send_notifications(
            [_uploaded("Foo")], f"{https_server.url}/hook"
        )

        assert failed == ["Foo"]
        assert https_server.requests == []

    def test_trusted_certificate_is_accepted(
        self, https_server, certificate, monkeypatch
    ):
        monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(certificate[0]))
        https_server.answers["POST", "/hook"] = (200, "ok")

        failed = slack.send_notifications(
            [_uploaded("Foo")], f"{https_server.url}/hook"
        )

        assert failed == []
        assert len(https_server.requests) == 1

    def test_certifi_has_a_usable_list_of_authorities(self):
        context = ssl.create_default_context(cafile=certifi.where())
        assert context.cert_store_stats()["x509_ca"] > 50


class TestGitHub:
    @pytest.fixture
    def git_info(self, server, monkeypatch):
        monkeypatch.setattr(gf, "Github", partial(gf.Github, base_url=server.url))
        server.answers["GET", "/repos/o/r"] = (
            200,
            {
                "id": 1,
                "full_name": "o/r",
                "default_branch": "main",
                "url": f"{server.url}/repos/o/r",
            },
        )
        return {
            "github_token": "abc",
            "override_repo_remote_ref": "o/r",
            "override_repo_url": "https://github.com/o/r",
            "override_trust_branch": "trust",
        }

    def test_opens_a_pull_request(self, server, git_info):
        server.answers["POST", "/repos/o/r/pulls"] = (201, {"number": 7})

        url = gf.create_pull_request(git_info, _uploaded("Foo.download"))

        assert url == "https://github.com/o/r/pull/7"
        request = server.requests[-1]
        assert request.headers["Authorization"].split() == ["token", "abc"]
        sent = json.loads(request.body)
        assert (sent["head"], sent["base"]) == ("trust", "main")
        assert sent["title"] == "Update Trust Information: Foo.download"

    def test_finds_the_pull_request_that_is_already_open(self, server, git_info):
        server.answers["POST", "/repos/o/r/pulls"] = (
            422,
            {
                "message": "Validation Failed",
                "errors": [
                    {
                        "resource": "PullRequest",
                        "code": "custom",
                        "message": "A pull request already exists for o:trust.",
                    }
                ],
            },
        )
        server.answers["GET", "/repos/o/r/pulls"] = (200, [{"number": 5}])

        url = gf.create_pull_request(git_info, _uploaded("Foo.download"))

        assert url == "https://github.com/o/r/pull/5"
        query = server.requests[-1].query
        assert (query["state"], query["head"]) == (["open"], ["o:trust"])

    def test_missing_trust_branch_means_no_pull_request(self, server, git_info):
        server.answers["POST", "/repos/o/r/pulls"] = (
            422,
            {
                "message": "Validation Failed",
                "errors": [
                    {"resource": "PullRequest", "field": "head", "code": "invalid"}
                ],
            },
        )

        assert gf.create_pull_request(git_info, _uploaded("Foo.download")) is None

    def test_opens_an_issue(self, server, git_info):
        server.answers["POST", "/repos/o/r/issues"] = (201, {"number": 9})
        recipe = _uploaded("Foo.download")
        recipe.results = {"failed": [{"message": "Something broke"}]}

        url = gf.create_issue_for_failed_recipes(git_info, [recipe])

        assert url == "https://github.com/o/r/issues/9"
        sent = json.loads(server.requests[-1].body)
        assert sent["labels"] == ["autopkg-failure"]
        assert "Something broke" in sent["body"]


def _jamf_package(package_id, name):
    """A package the way Jamf Pro's API returns it, with every field."""
    return {
        "id": package_id,
        "packageName": name,
        "fileName": name,
        "categoryId": "-1",
        "info": "",
        "notes": "",
        "priority": 10,
        "osRequirements": "",
        "fillUserTemplate": False,
        "indexed": False,
        "fillExistingUsers": False,
        "swu": False,
        "rebootRequired": False,
        "selfHealNotify": False,
        "selfHealingAction": None,
        "osInstall": False,
        "serialNumber": None,
        "parentPackageId": None,
        "basePath": None,
        "suppressUpdates": False,
        "cloudTransferStatus": "READY",
        "ignoreConflicts": False,
        "suppressFromDock": False,
        "suppressEula": False,
        "suppressRegistration": False,
        "installLanguage": None,
        "md5": None,
        "sha256": None,
        "hashType": "SHA_512",
        "hashValue": None,
        "size": None,
        "osInstallerVersion": None,
        "manifest": None,
        "manifestFileName": None,
        "format": None,
    }


class TestJamf:
    @pytest.fixture(autouse=True)
    def jamf(self, server, monkeypatch):
        # The wrapper always uses HTTPS, which TestHttps covers
        monkeypatch.setattr(
            jamf_pro_sdk,
            "JamfProClient",
            partial(
                jamf_pro_sdk.JamfProClient,
                session_config=jamf_pro_sdk.SessionConfig(scheme="http"),
            ),
        )
        server.answers["POST", "/api/v1/oauth/token"] = (
            200,
            {"access_token": "abc", "expires_in": 60, "scope": "api-role:1"},
        )

    def test_links_packages_from_every_page(self, server):
        pages = {"0": _jamf_package("5", "Foo.pkg"), "1": _jamf_package("6", "Bar.pkg")}
        server.answers["GET", "/api/v1/packages"] = (
            200,
            lambda request: {
                "totalCount": 2,
                "results": [pages[request.query["page"][0]]],
            },
        )
        errors = []

        links = rp.build_pkg_map(server.url, "id", "secret", errors=errors)

        assert errors == []
        page = f"{server.url}/view/settings/computer-management/packages"
        assert links == {"Foo.pkg": f"{page}/5", "Bar.pkg": f"{page}/6"}
        sign_in, *lookups = server.requests
        assert parse_qs(sign_in.body)["client_id"] == ["id"]
        assert {r.headers["Authorization"] for r in lookups} == {"Bearer abc"}

    def test_links_policies(self, server):
        server.answers["GET", "/JSSResource/policies"] = (
            200,
            {"policies": [{"id": 3, "name": "Install Foo"}]},
        )
        errors = []

        links = rp.build_policy_map(server.url, "id", "secret", errors=errors)

        assert errors == []
        assert links == {"Install Foo": f"{server.url}/policies.html?id=3"}
        assert server.requests[-1].headers["Accept"] == "application/json"

    def test_refused_sign_in_is_reported(self, server):
        server.answers["POST", "/api/v1/oauth/token"] = (401, {"error": "invalid"})
        errors = []

        assert rp.build_pkg_map(server.url, "id", "wrong", errors=errors) == {}
        assert len(errors) == 1
        assert "401" in errors[0]
