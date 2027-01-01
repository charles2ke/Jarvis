import ipaddress
import json
import socket
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

from jarvis import homeassistant
from jarvis.homeassistant import HomeAssistantError
from jarvis.skills import build_default_registry

TOKEN = "made-up-token"


def environ(url="http://127.0.0.1:8123", **changes):
    values = {
        "JARVIS_HOME_ASSISTANT_ENABLED": "1",
        "JARVIS_HOME_ASSISTANT_URL": url,
        "JARVIS_HOME_ASSISTANT_TOKEN": TOKEN,
    }
    return {**values, **changes}


class FakeHome(BaseHTTPRequestHandler):
    """Answers the conversation API; ``status`` and ``answer`` are set by each test."""

    status = 200
    answer = {}
    requests = []

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.requests.append((self.path, self.headers.get("Authorization"), json.loads(body)))
        self.send_response(self.status)
        if self.status == 302:
            self.send_header("Location", "http://127.0.0.1:1/elsewhere")
        self.end_headers()
        self.wfile.write(json.dumps(self.answer).encode())

    def log_message(self, *_):
        pass


class SendTests(unittest.TestCase):
    def setUp(self):
        FakeHome.status, FakeHome.requests = 200, []
        FakeHome.answer = self.reply("Turned off the light")
        self.server = HTTPServer(("127.0.0.1", 0), FakeHome)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.environ = environ(f"http://127.0.0.1:{self.server.server_port}/")

    @staticmethod
    def reply(speech, kind="action_done"):
        return {"response": {"response_type": kind, "speech": {"plain": {"speech": speech}}}}

    def test_sends_the_words_with_the_token(self):
        reply = homeassistant.send("turn off the stairs light", self.environ)
        self.assertEqual(reply, "Home Assistant: Turned off the light")
        path, authorization, body = FakeHome.requests[0]
        self.assertEqual(path, "/api/conversation/process")
        self.assertEqual(authorization, "Bearer " + TOKEN)
        self.assertEqual(body["text"], "turn off the stairs light")

    def test_errors_are_explained(self):
        FakeHome.answer = self.reply("No such device", "error")
        self.assertIn("could not do that: No such device", homeassistant.send("x", self.environ))
        for status, expected in ((401, "did not accept the token"), (500, "status 500"), (302, "302")):
            FakeHome.status = status
            with self.subTest(status=status), self.assertRaisesRegex(HomeAssistantError, expected):
                homeassistant.send("x", self.environ)
        FakeHome.status, FakeHome.answer = 200, ["odd"]
        with self.assertRaisesRegex(HomeAssistantError, "could not be read"):
            homeassistant.send("x", self.environ)


class AddressTests(unittest.TestCase):
    def test_only_local_address_ranges_are_accepted(self):
        for address in (
            "10.0.0.1", "172.16.0.1", "172.31.255.254", "192.168.1.5",
            "127.0.0.1", "169.254.1.1", "::1", "fd00::1", "fe80::1",
            "::ffff:192.168.1.5",
        ):
            with self.subTest(address=address):
                self.assertTrue(homeassistant._is_local(address))
        for address in (
            "0.0.0.0", "172.15.255.255", "172.32.0.1", "192.0.0.1",
            "198.18.0.1", "8.8.8.8", "::", "2001:db8::1",
            "2002:c000:0201::1", "2001:0:4136:e378::1", "::ffff:8.8.8.8",
        ):
            with self.subTest(address=address):
                self.assertFalse(homeassistant._is_local(address))

    def test_http_dns_rejects_tunnels_and_mapped_public_addresses(self):
        local = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.5", 8123))
        opener = mock.Mock()
        for address in ("2002:c000:0201::1", "2001:0:4136:e378::1", "::ffff:8.8.8.8"):
            record = (socket.AF_INET6, socket.SOCK_STREAM, 6, "", (address, 8123, 0, 0))
            for records in ([record], [local, record]):
                with self.subTest(address=address, mixed=len(records) > 1):
                    with mock.patch.object(homeassistant.socket, "getaddrinfo", return_value=records):
                        with self.assertRaisesRegex(HomeAssistantError, "must use https"):
                            homeassistant.send("test", environ("http://homeassistant.local:8123"), opener)
                    opener.assert_not_called()

    def test_http_dns_accepts_and_pins_mapped_local_address(self):
        mapped = (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("::ffff:192.168.1.5", 8123, 0, 0))
        response = mock.MagicMock()
        response.__enter__.return_value.read.return_value = json.dumps(SendTests.reply("done")).encode()
        opener = mock.Mock(return_value=response)
        with mock.patch.object(homeassistant.socket, "getaddrinfo", return_value=[mapped]):
            homeassistant.send("test", environ("http://homeassistant.local:8123"), opener)
        request = opener.call_args.args[0]
        address = ipaddress.ip_address(mapped[4][0])
        self.assertEqual(request.full_url, f"http://[{address}]:8123/api/conversation/process")
        self.assertEqual(request.get_header("Host"), "homeassistant.local:8123")

    def test_scoped_ipv6_url_is_accepted_and_pinned_with_scope(self):
        record = (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("fe80::1", 8123, 0, 7))
        response = mock.MagicMock()
        response.__enter__.return_value.read.return_value = json.dumps(
            SendTests.reply("done")
        ).encode()
        opener = mock.Mock(return_value=response)
        url = "http://[fe80::1%25eth0]:8123"

        self.assertEqual(homeassistant.base_url(environ(url)), url)
        with mock.patch.object(homeassistant.socket, "getaddrinfo", return_value=[record]) as resolve:
            homeassistant.send("test", environ(url), opener)

        resolve.assert_called_once_with("fe80::1%eth0", 8123, type=socket.SOCK_STREAM)
        request = opener.call_args.args[0]
        self.assertEqual(
            request.full_url,
            "http://[fe80::1%257]:8123/api/conversation/process",
        )
        self.assertEqual(request.host, "[fe80::1%7]:8123")
        self.assertEqual(request.get_header("Host"), "[fe80::1%25eth0]:8123")

    def test_scoped_ipv6_reaches_real_urllib_client_with_decoded_zone(self):
        record = (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("fe80::1", 8123, 0, 7))
        real_getaddrinfo = socket.getaddrinfo
        seen_hosts = []
        FakeHome.status, FakeHome.requests = 200, []
        FakeHome.answer = SendTests.reply("Turned off the light")
        server = HTTPServer(("127.0.0.1", 0), FakeHome)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def resolve(host, port, family=0, type=0, proto=0, flags=0):
            seen_hosts.append(host)
            if host == "homeassistant.local":
                return [(*record[:4], ("fe80::1", port, 0, 7))]
            if host == "fe80::1%7":
                return real_getaddrinfo("127.0.0.1", port, family, type, proto, flags)
            return real_getaddrinfo(host, port, family, type, proto, flags)

        with mock.patch.object(homeassistant.socket, "getaddrinfo", side_effect=resolve):
            result = homeassistant.send(
                "test",
                environ(f"http://homeassistant.local:{server.server_port}"),
            )

        self.assertEqual(result, "Home Assistant: Turned off the light")
        self.assertEqual(seen_hosts, ["homeassistant.local", "fe80::1%7"])
        self.assertEqual(FakeHome.requests[0][0], "/api/conversation/process")

    def test_http_link_local_dns_requires_and_preserves_scope(self):
        record = (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("fe80::2", 8123, 0, 9))
        response = mock.MagicMock()
        response.__enter__.return_value.read.return_value = json.dumps(
            SendTests.reply("done")
        ).encode()
        opener = mock.Mock(return_value=response)
        with mock.patch.object(homeassistant.socket, "getaddrinfo", return_value=[record]):
            homeassistant.send("test", environ("http://homeassistant.local:8123"), opener)
        self.assertEqual(
            opener.call_args.args[0].full_url,
            "http://[fe80::2%259]:8123/api/conversation/process",
        )

        unscoped = (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("fe80::2", 8123, 0, 0))
        opener.reset_mock()
        with mock.patch.object(homeassistant.socket, "getaddrinfo", return_value=[unscoped]):
            with self.assertRaisesRegex(HomeAssistantError, "could not be resolved"):
                homeassistant.send("test", environ("http://homeassistant.local:8123"), opener)
        opener.assert_not_called()

    def test_http_link_local_dns_preserves_scope_from_address_text(self):
        for scope_id, expected_scope in ((0, "eth0"), (9, "9")):
            with self.subTest(scope_id=scope_id):
                record = (
                    socket.AF_INET6, socket.SOCK_STREAM, 6, "",
                    ("fe80::2%eth0", 8123, 0, scope_id),
                )
                with mock.patch.object(homeassistant.socket, "getaddrinfo", return_value=[record]):
                    pinned, host = homeassistant._pin_http("http://homeassistant.local:8123")
                self.assertEqual(pinned, f"http://[fe80::2%25{expected_scope}]:8123")
                self.assertEqual(host, "homeassistant.local:8123")

    def test_the_token_is_kept_off_open_networks(self):
        for url in ("http://homeassistant.local:8123", "http://192.168.1.5:8123", "http://home",
                    "http://[::1]:8123", "http://[fe80::1%25eth0]:8123",
                    "https://home.example.com", "https://[2001:4860::1%25eth0]:8123"):
            with self.subTest(url=url):
                self.assertEqual(homeassistant.base_url(environ(url)), url)
        for url in ("http://home.example.com", "http://8.8.8.8", "ftp://home", "", "home:8123",
                    "https://user:" + "secret@home.example.com", "http://home/?x=1", "http://home:99999",
                    "http://134744072", "http://0x08080808", "http://8%2e8%2e8%2e8",
                    "http://[fe80::1%eth0]:8123", "http://[fe80::1%25]:8123",
                    "http://[2001:4860::1%25eth0]:8123"):
            with self.subTest(url=url), self.assertRaises(HomeAssistantError) as caught:
                homeassistant.base_url(environ(url))
            self.assertNotIn("secret", str(caught.exception))

    def test_http_hostname_is_resolved_and_pinned(self):
        private = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.5", 8123))
        public = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 8123))
        response = mock.MagicMock()
        response.__enter__.return_value.read.return_value = json.dumps(
            SendTests.reply("done")
        ).encode()
        opener = mock.Mock(return_value=response)
        with mock.patch.object(homeassistant.socket, "getaddrinfo", return_value=[private]):
            homeassistant.send("test", environ("http://homeassistant.local:8123"), opener)
        request = opener.call_args.args[0]
        self.assertEqual(request.full_url, "http://192.168.1.5:8123/api/conversation/process")
        self.assertEqual(request.get_header("Host"), "homeassistant.local:8123")
        opener.reset_mock()
        with mock.patch.object(homeassistant.socket, "getaddrinfo", return_value=[private, public]):
            with self.assertRaises(HomeAssistantError):
                homeassistant.send("test", environ("http://homeassistant.local:8123"), opener)
        opener.assert_not_called()


class SkillTests(unittest.TestCase):
    def setUp(self):
        self.registry = build_default_registry()

    def test_nothing_is_sent_until_enabled(self):
        opener = mock.Mock()
        match = self.registry.get("home-assistant").match("turn off the stairs light")
        values = environ(JARVIS_HOME_ASSISTANT_ENABLED="")
        reply = homeassistant.handle(match, None, values, opener)
        opener.assert_not_called()
        self.assertIn("nothing was sent", reply)

    def test_long_command_is_not_sent(self):
        skill = self.registry.get("home-assistant")
        for size in (homeassistant.MAX_TEXT, homeassistant.MAX_TEXT + 1):
            with self.subTest(size=size):
                command = "x" * size
                match = skill.match("ask home assistant to " + command)
                with mock.patch.object(homeassistant, "send", return_value="done") as send:
                    reply = homeassistant.handle(match, None, environ())
                if size == homeassistant.MAX_TEXT:
                    send.assert_called_once_with(command, mock.ANY, None)
                    self.assertEqual(reply, "done")
                else:
                    send.assert_not_called()
                    self.assertIn("nothing was sent", reply)

    def test_which_messages_are_commands(self):
        for text in ("turn the kitchen lights on", "dim the bedroom lamp to 30%",
                     "close the garage door", "set the thermostat to 21 degrees",
                     "ask home assistant to start the vacuum"):
            with self.subTest(text=text):
                self.assertEqual(self.registry.resolve(text)[0].name, "home-assistant")
        for text in ("turn off suggestions", "turn off my alarm", "what is a light year?",
                     "how do I turn on the light?"):
            with self.subTest(text=text):
                found = self.registry.resolve(text)
                self.assertNotEqual(found and found[0].name, "home-assistant")


if __name__ == "__main__":
    unittest.main()
