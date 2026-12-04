"""Tests for the document-search PDF download boundary."""
import socket

import pytest

from pdf_extract import ExtractionError
from remote_pdf import PublicHTTPSConnection, download_pdf, is_pdf_link


@pytest.mark.parametrize(("link", "expected"), [
    ("https://manufacturer.example/Device%20Manual.PDF?revision=2", True),
    ("https://manufacturer.example/manual.html", False),
    ("http://manufacturer.example/manual.pdf", False),
])
def test_direct_pdf_link(link, expected):
    assert is_pdf_link(link) is expected


def test_pdf_download_rejects_nonpublic_dns_before_connecting(monkeypatch):
    def connect(*args, **kwargs):
        pytest.fail("A nonpublic address must be discarded before connecting")

    monkeypatch.setattr(socket, "getaddrinfo", lambda *_: [
        (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("127.0.0.1", 443)),
    ])
    monkeypatch.setattr(socket, "create_connection", connect)
    with pytest.raises(ExtractionError, match="public host"):
        PublicHTTPSConnection("manufacturer.example").connect()


def test_download_rejects_a_non_pdf_response(monkeypatch):
    class Response:
        status = 200
        length = 18

        def read1(self, _size):
            return b"<html>Login</html>"

    class Connection:
        def __init__(self, _host, timeout):
            self.timeout = timeout

        def request(self, *_args, **_kwargs):
            pass

        def getresponse(self):
            return Response()

        def close(self):
            pass

    monkeypatch.setattr("remote_pdf.PublicHTTPSConnection", Connection)
    with pytest.raises(ExtractionError, match="did not return a PDF"):
        download_pdf("https://manufacturer.example/manual.pdf")
