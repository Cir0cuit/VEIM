"""What the user is told when a download fails.

The UI prints whatever the transfer hands back. Before describe_failure() that
was the raw requests exception: three hundred characters naming a urllib3 pool
class and a line in _ssl.c.
"""
import errno
import socket

import pytest
import requests
import urllib3

from src.core.downloader import (ArchiveError, ChecksumError, InsufficientSpaceError,
                                 describe_failure, is_offline_error)
from src.core.recipe_base import ScrapeError

URL = "https://cdimage.debian.org/debian-cd/current-live/amd64/x.iso"


def with_request(exc, url=URL):
    exc.request = requests.Request(method="GET", url=url).prepare()
    return exc


def test_expired_certificate_reads_as_a_sentence():
    """The real failure this was written for: a Debian mirror whose
    certificate had expired."""
    raw = ("HTTPSConnectionPool(host='chuangtzu.ftp.acc.umu.se', port=443): "
           "Max retries exceeded with url: /debian-cd/current-live/amd64/"
           "iso-hybrid/debian-live-13.7.0-amd64-gnome.iso (Caused by "
           "SSLError(SSLCertVerificationError(1, '[SSL: CERTIFICATE_VERIFY_FAILED] "
           "certificate verify failed: certificate has expired (_ssl.c:1082)')))")
    message = describe_failure(
        with_request(requests.exceptions.SSLError(raw),
                     "https://chuangtzu.ftp.acc.umu.se/debian-cd/x.iso"),
        URL)

    assert "certificate" in message and "could not be verified" in message
    # The same error comes from a wrong clock and from an inspected network,
    # so the mirror is not the only one named.
    assert "date" in message and "antivirus" in message
    assert "not on your machine" not in message
    assert "chuangtzu.ftp.acc.umu.se" in message
    assert "HTTPSConnectionPool" not in message
    assert "_ssl.c" not in message
    assert len(message) < 200


def test_host_falls_back_to_the_requested_url():
    message = describe_failure(requests.exceptions.SSLError("boom"), URL)
    assert "cdimage.debian.org" in message


def test_missing_file():
    response = requests.Response()
    response.status_code = 404
    exc = with_request(requests.exceptions.HTTPError("404"))
    exc.response = response
    assert "no longer has this file" in describe_failure(exc, URL)


def test_server_trouble():
    response = requests.Response()
    response.status_code = 503
    exc = with_request(requests.exceptions.HTTPError("503"))
    exc.response = response
    assert "HTTP 503" in describe_failure(exc, URL)


def test_unreachable_mirror():
    message = describe_failure(requests.exceptions.ConnectionError("no route"), URL)
    assert "Could not reach the mirror" in message
    assert "cdimage.debian.org" in message


def test_timeout():
    assert "stopped responding" in describe_failure(
        requests.exceptions.ReadTimeout("slow"), URL)


def test_disk_error_names_the_drive_not_the_network():
    message = describe_failure(OSError(28, "No space left on device"), URL)
    assert "Could not write to the drive" in message
    assert "No space left on device" in message


def test_the_app_s_own_errors_pass_through_unchanged():
    """These already read well and say something describe_failure cannot."""
    for exc in (InsufficientSpaceError("Not enough space on the drive! Required: 4.2 GB"),
                ChecksumError("checksum mismatch, the file was deleted"),
                ArchiveError("expected exactly one .iso inside the archive")):
        assert describe_failure(exc, URL) == str(exc)


def test_an_unexpected_error_is_still_trimmed():
    message = describe_failure(ValueError("x" * 500), URL)
    assert len(message) <= 200
    assert message.endswith("...")


def test_a_network_error_without_a_requests_type_is_not_blamed_on_the_drive():
    for exc in (ConnectionResetError(errno.ECONNRESET, "Connection reset by peer"),
                socket.gaierror(11001, "getaddrinfo failed"),
                OSError("no route to host")):
        message = describe_failure(exc, URL)
        assert "Could not reach the mirror" in message, exc


def test_a_drive_that_is_gone_is_named():
    assert "drive was disconnected" in describe_failure(OSError(errno.ENODEV, "No such device"))


def test_a_timeout_wrapped_by_requests_is_still_a_timeout():
    """A read that times out in the middle of a body arrives like this."""
    inner = urllib3.exceptions.ReadTimeoutError(None, URL, "Read timed out.")
    assert "stopped responding" in describe_failure(
        requests.exceptions.ConnectionError(inner), URL)


def unreachable(inner):
    """What requests raises when no connection comes about."""
    return requests.exceptions.ConnectionError(
        urllib3.exceptions.MaxRetryError(None, URL, inner))


NO_CONNECTION = [
    urllib3.exceptions.NewConnectionError(None, "Failed to establish a new connection: refused"),
    # What a failed lookup raises. urllib3 1.26 has no class of its own for it.
    getattr(urllib3.exceptions, "NameResolutionError",
            lambda host, conn, e: urllib3.exceptions.NewConnectionError(conn, str(e)))(
                "mirror.example", None, socket.gaierror(11001, "getaddrinfo failed")),
]


@pytest.mark.parametrize("inner", NO_CONNECTION, ids=["refused", "lookup"])
def test_no_connection_is_not_a_mirror_that_stopped_responding(inner):
    """urllib3 derives both from its timeout error."""
    exc = unreachable(inner)
    message = describe_failure(exc, URL)
    assert message == "Could not reach the mirror (cdimage.debian.org). Check your connection."
    message = describe_failure(scrape_error(exc))
    assert message == "Could not reach elementary.io (no connection). Check your connection."


def test_a_connection_that_timed_out_did():
    inner = urllib3.exceptions.NewConnectionError(None, "Failed to establish a new connection")
    inner.__cause__ = TimeoutError("the other side did not answer")
    assert "stopped responding" in describe_failure(unreachable(inner), URL)
    inner = urllib3.exceptions.ConnectTimeoutError(None, "Connection to mirror timed out.")
    assert "stopped responding" in describe_failure(unreachable(inner), URL)


# ------------------------------------------- what a recipe could not find out

NO_ROUTE = ("HTTPSConnectionPool(host='elementary.io', port=443): Max retries exceeded with "
            "url: / (Caused by NameResolutionError(\"<urllib3.connection.HTTPSConnection object "
            "at 0x000001>: Failed to resolve 'elementary.io' ([Errno 11001] getaddrinfo failed)\"))")
RAW = ("HTTPSConnectionPool", "urllib3", "Errno", "Max retries", "0x", "Client Error", "url:")


def scrape_error(exc, reason="could not reach elementary.io ({e})", chained=True):
    """As a recipe raises it."""
    if not chained:
        return ScrapeError("elementary OS", reason.format(e=exc))
    try:
        try:
            raise exc
        except Exception as e:
            raise ScrapeError("elementary OS", reason.format(e=e))
    except ScrapeError as e:
        return e


@pytest.mark.parametrize("chained", [True, False])
@pytest.mark.parametrize("exc, says", [
    (requests.exceptions.ConnectionError(NO_ROUTE), "(no connection)"),
    (requests.exceptions.ReadTimeout("HTTPSConnectionPool(host='elementary.io', port=443): "
                                     "Read timed out. (read timeout=25)"), "(it stopped responding)"),
    (requests.exceptions.HTTPError("404 Client Error: Not Found for url: https://elementary.io/"),
     "(HTTP 404)"),
    (requests.exceptions.SSLError("HTTPSConnectionPool(host='elementary.io', port=443): Max "
                                  "retries exceeded with url: / (Caused by SSLError("
                                  "SSLCertVerificationError(1, '[SSL: CERTIFICATE_VERIFY_FAILED] "
                                  "certificate verify failed')))"), "certificate could not be verified"),
], ids=["offline", "timeout", "404", "certificate"])
def test_a_recipe_s_reason_holds_no_library_text(exc, says, chained):
    message = describe_failure(scrape_error(exc, chained=chained))
    assert "ould not reach elementary.io" in message
    assert says in message
    assert not any(raw in message for raw in RAW), message


def test_only_a_missing_connection_is_called_one():
    offline = scrape_error(requests.exceptions.ConnectionError(NO_ROUTE))
    assert is_offline_error(offline)
    assert is_offline_error(scrape_error(requests.exceptions.ConnectionError(NO_ROUTE), chained=False))
    assert "Check your connection" in describe_failure(offline)
    assert "current release" not in describe_failure(offline)

    for exc in (ScrapeError("Arch", "no ISO listed"), ValueError("x"), OSError(28, "No space left"),
                requests.exceptions.SSLError("certificate verify failed"),
                scrape_error(requests.exceptions.HTTPError("503 Server Error: x for url: y"))):
        assert not is_offline_error(exc), exc
    for exc in (requests.exceptions.ConnectTimeout("x"), requests.exceptions.ConnectionError("x"),
                TimeoutError("x"), ConnectionRefusedError("x")):
        assert is_offline_error(exc), exc


def test_a_recipe_s_own_words_are_left_alone():
    message = describe_failure(ScrapeError("Arch", "the mirror lists no ISO (checked 3 folders)"))
    assert message == "Couldn't find a current release - the mirror lists no ISO (checked 3 folders)"
