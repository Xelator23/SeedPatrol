from types import SimpleNamespace

import unittest
import requests

from linkcheck.clients import ClientError, QbitClient, RadarrClient, movie_url


class Response:
    def __init__(self, status=200, data=None, text="", content=b"", content_type="application/json"):
        self.status_code = status
        self.data = [] if data is None else data
        self.text = text
        self.content = content
        self.headers = {"Content-Type": content_type}

    def json(self):
        if isinstance(self.data, Exception):
            raise self.data
        return self.data


class Session:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
        self.headers = {}

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    def close(self):
        pass


def make_config():
    return SimpleNamespace(radarr_url="http://radarr:7878/radarr", radarr_public_url="http://public:7878/radarr",
                           radarr_api_key="API-SECRET", qbit_url="http://qbit:8080", qbit_username="admin",
                           qbit_password="PASSWORD-SECRET", request_timeout=12)


def test_qbit_only_posts_auth_and_reads_full_torrent_details(config):
    session = Session([Response(text="Ok."), Response(data=[{"hash": "abc"}]),
                       Response(data=[{"url": "https://tracker.example/secret"}]),
                       Response(data=[{"name": "movie.mkv", "progress": 1}])])
    client = QbitClient(config, session)
    client.login()
    client.torrents()
    client.trackers("abc")
    client.files("abc")
    assert [call[0] for call in session.calls] == ["POST", "GET", "GET", "GET"]
    assert session.calls[1][1].endswith("/api/v2/torrents/info")
    assert "params" not in session.calls[1][2]
    assert all(call[2]["timeout"] == 12 and call[2]["allow_redirects"] is False for call in session.calls)
    assert session.calls[2][2]["params"] == {"hash": "abc"}
    assert session.headers["Referer"] == "http://qbit:8080/"
    assert session.trust_env is False


def test_qbit_new_login_response_204_is_supported(config):
    QbitClient(config, Session([Response(status=204)])).login()


def test_qbit_invalid_password_is_rejected_without_leaking_it(config):
    with unittest.TestCase().assertRaisesRegex(ClientError, "Anmeldung") as error:
        QbitClient(config, Session([Response(text="Fails.")])).login()
    assert config.qbit_password not in str(error.exception)


def test_explicit_no_credentials_uses_existing_trusted_network_policy(config):
    config.qbit_username = config.qbit_password = ""
    session = Session([])
    QbitClient(config, session).login()
    assert session.calls == []


def test_radarr_api_key_header_and_basepath(config):
    session = Session([Response(data=[{"id": 1}])])
    assert RadarrClient(config, session).movies() == [{"id": 1}]
    assert session.headers["X-Api-Key"] == "API-SECRET"
    assert session.calls[0][1] == "http://radarr:7878/radarr/api/v3/movie"
    assert "API-SECRET" not in session.calls[0][1]


def test_errors_are_safe_and_non_json_responses_rejected(config, response):
    with unittest.TestCase().assertRaises(ClientError) as error:
        RadarrClient(config, Session([response])).movies()
    assert "SECRET" not in str(error.exception)
    assert "http://" not in str(error.exception)


def test_posters_are_read_from_radarr_only(config):
    session = Session([Response(content=b"image bytes", content_type="image/jpeg; charset=binary")])
    assert RadarrClient(config, session).poster(42) == (b"image bytes", "image/jpeg")
    assert session.calls[0][1] == "http://radarr:7878/radarr/api/v3/mediacover/42/poster.jpg"
    assert session.headers["X-Api-Key"] == config.radarr_api_key
    assert config.radarr_api_key not in session.calls[0][1]
    assert session.calls[0][2]["allow_redirects"] is False


def test_poster_api_route_without_url_base(config):
    config.radarr_url = "http://radarr:7878"
    session = Session([Response(content=b"image bytes", content_type="image/jpeg")])
    assert RadarrClient(config, session).poster(42) == (b"image bytes", "image/jpeg")
    assert session.calls[0][1] == "http://radarr:7878/api/v3/mediacover/42/poster.jpg"
    assert session.headers["X-Api-Key"] == config.radarr_api_key
    assert config.radarr_api_key not in session.calls[0][1]


def test_poster_html_login_page_is_rejected(config):
    session = Session([Response(content=b"<html>Login</html>", content_type="text/html")])
    with unittest.TestCase().assertRaisesRegex(ClientError, "Filmcover"):
        RadarrClient(config, session).poster(42)


def test_poster_redirect_is_not_followed(config):
    session = Session([Response(status=302, content_type="text/html")])
    with unittest.TestCase().assertRaisesRegex(ClientError, "Weiterleitung") as error:
        RadarrClient(config, session).poster(42)
    assert session.calls[0][2]["allow_redirects"] is False
    assert len(session.calls) == 1
    assert config.radarr_api_key not in str(error.exception)


def test_svg_poster_is_rejected(config):
    session = Session([Response(content=b"<svg>", content_type="image/svg+xml")])
    with unittest.TestCase().assertRaisesRegex(ClientError, "Filmcover"):
        RadarrClient(config, session).poster(42)


def test_movie_link_uses_slug_or_tmdb_not_internal_id(config):
    assert movie_url(config, {"id": 7, "titleSlug": "123-test"}).endswith("/movie/123-test")
    assert movie_url(config, {"id": 7, "tmdbId": 123}).endswith("/movie/123")
    assert movie_url(config, {"id": 7}) == "http://public:7878/radarr/"


def test_credential_url_is_rejected(config):
    config.radarr_url = "http://user:secret@radarr/"
    with unittest.TestCase().assertRaises(ClientError) as error:
        RadarrClient(config, Session([]))
    assert "secret" not in str(error.exception)


def load_tests(loader, tests, pattern):
    suite = unittest.TestSuite()
    for name, function in sorted(globals().copy().items()):
        if not name.startswith("test_") or not callable(function):
            continue
        arguments = ([Response(status=302), Response(status=401), Response(status=500),
                      Response(data={"error": "SECRET"}), Response(data=ValueError("SECRET")),
                      requests.ConnectionError("http://secret/password")]
                     if name == "test_errors_are_safe_and_non_json_responses_rejected" else [None])
        for index, argument in enumerate(arguments):
            def invoke(function=function, argument=argument):
                if argument is None:
                    function(make_config())
                else:
                    function(make_config(), argument)
            invoke.__name__ = name + ("_" + str(index) if len(arguments) > 1 else "")
            suite.addTest(unittest.FunctionTestCase(invoke, description=invoke.__name__))
    return suite
