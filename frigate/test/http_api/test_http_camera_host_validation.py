"""Tests for host validation on the camera probe endpoints."""

import unittest
from unittest.mock import patch

import requests
from fastapi.testclient import TestClient

from frigate.api.camera import _is_valid_host
from frigate.test.http_api.base_http_test import AuthTestClient, BaseTestHttp


class TestIsValidHost(unittest.TestCase):
    def test_accepts_host_and_optional_port(self):
        for host in (
            "192.168.1.50",
            "192.168.1.50:80",
            "camera.local",
            "cam-1.example.com:8000",
        ):
            with self.subTest(host=host):
                self.assertTrue(_is_valid_host(host))

    def test_rejects_anything_after_the_port(self):
        for host in (
            "10.0.0.1:80/path",
            "10.0.0.1:80?x=1",
            "10.0.0.1:80#frag",
            "10.0.0.1:80@other.local",
            "10.0.0.1:80\\path",
            "10.0.0.1:80 ",
            "10.0.0.1:8\n0",
            "10.0.0.1:",
            "10.0.0.1:abc",
            "10.0.0.1:0",
            "10.0.0.1:65536",
            "10.0.0.1:80:81",
        ):
            with self.subTest(host=host):
                self.assertFalse(_is_valid_host(host))


class TestReolinkDetectRequest(BaseTestHttp):
    def setUp(self):
        super().setUp([])
        self.app = self.create_app()

    def client(self) -> TestClient:
        return AuthTestClient(self.app)

    def test_invalid_host_is_rejected_before_request(self):
        with patch("frigate.api.camera.requests.get") as get:
            with self.client() as client:
                response = client.get(
                    "/reolink/detect",
                    params={
                        "host": "10.0.0.1:80/path",
                        "username": "admin",
                        "password": "pw",
                    },
                )

        self.assertEqual(response.status_code, 400)
        get.assert_not_called()

    def test_redirect_is_reported_and_not_followed(self):
        redirect = requests.Response()
        redirect.status_code = 302
        redirect.headers["Location"] = "http://192.168.1.51/"
        redirect._content = b"<html>Found</html>"

        with patch("frigate.api.camera.requests.get", return_value=redirect) as get:
            with self.client() as client:
                response = client.get(
                    "/reolink/detect",
                    params={
                        "host": "192.168.1.50:80",
                        "username": "admin",
                        "password": "pw",
                    },
                )

        get.assert_called_once()
        self.assertIs(get.call_args.kwargs.get("allow_redirects"), False)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {
                "success": False,
                "protocol": None,
                "message": "Failed to connect to camera API: HTTP 302",
            },
        )


if __name__ == "__main__":
    unittest.main()
