"""Fetch a public HTTPS document without following unvalidated redirects."""
from http.client import HTTPException, HTTPSConnection
from ipaddress import ip_address
import socket
from pathlib import PurePosixPath
from time import monotonic
from urllib.parse import unquote, urljoin, urlsplit

from pdf_extract import ExtractionError, MAX_BYTES


def is_pdf_link(url):
    """Recognize direct PDF links returned by document search."""
    try:
        parsed = urlsplit(url)
        return (parsed.scheme == "https" and bool(parsed.hostname) and parsed.port in (None, 443)
                and parsed.username is None and parsed.password is None
                and unquote(parsed.path).lower().endswith(".pdf"))
    except ValueError:
        return False


class PublicHTTPSConnection(HTTPSConnection):
    """Connect to a vetted address while verifying TLS for the original host."""

    def connect(self):
        addresses = [info[-1] for info in socket.getaddrinfo(self.host, self.port, socket.AF_INET, socket.SOCK_STREAM)]
        for address in addresses:
            ip = ip_address(address[0])
            if not (ip.is_global and not ip.is_multicast and not ip.is_reserved):
                raise ExtractionError("The PDF link is not on a public host.")
        for address in addresses:
            try:
                with_socket = socket.create_connection(address, self.timeout)
            except OSError:
                continue
            try:
                self.sock = self._context.wrap_socket(with_socket, server_hostname=self.host)
            except OSError:
                with_socket.close()
                raise
            return
        raise OSError("No connection to the public PDF host.")


def download_pdf(url):
    """Return the filename and bounded PDF bytes for one search result."""
    original_name = PurePosixPath(unquote(urlsplit(url).path)).name
    deadline = monotonic() + 25
    for _ in range(5):
        try:
            target = urlsplit(url)
            if (target.scheme != "https" or not target.hostname or target.port not in (None, 443)
                    or target.username is not None or target.password is not None):
                raise ExtractionError("This PDF link needs a public HTTPS address. Open it and upload the PDF.")
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise TimeoutError
            connection = PublicHTTPSConnection(target.hostname, timeout=min(8, remaining))
            try:
                path = target.path or "/"
                if target.query:
                    path += "?" + target.query
                connection.request("GET", path, headers={"Accept": "application/pdf, */*;q=0.5",
                                                          "User-Agent": "MedEquiDocSearch/1.0"})
                response = connection.getresponse()
                if response.status in (301, 302, 303, 307, 308) and response.getheader("Location"):
                    url = urljoin(url, response.getheader("Location"))
                    continue
                if response.status != 200:
                    raise ExtractionError("The PDF site did not allow the download. Open it and upload the PDF.")
                if response.length is not None and response.length > MAX_BYTES:
                    raise ExtractionError("The linked PDF exceeds the 25 MB limit.")
                payload = bytearray()
                while len(payload) <= MAX_BYTES:
                    if monotonic() >= deadline:
                        raise TimeoutError
                    chunk = response.read1(min(65536, MAX_BYTES + 1 - len(payload)))
                    if not chunk:
                        break
                    payload.extend(chunk)
                    if not b"%PDF-".startswith(payload) and not payload.startswith(b"%PDF-"):
                        raise ExtractionError("The link did not return a PDF. Open it and upload the file.")
                if len(payload) > MAX_BYTES:
                    raise ExtractionError("The linked PDF exceeds the 25 MB limit.")
                if not payload.startswith(b"%PDF-"):
                    raise ExtractionError("The link did not return a PDF. Open it and upload the file.")
                return original_name, bytes(payload)
            finally:
                connection.close()
        except ExtractionError:
            raise
        except (OSError, HTTPException, ValueError) as exc:
            raise ExtractionError("The linked PDF could not be downloaded. Open it and upload the PDF.") from exc
    raise ExtractionError("The PDF site redirected too many times. Open it and upload the PDF.")
