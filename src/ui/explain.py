"""Why a release could not be looked up, for the user."""
import requests

from src.core.downloader import CHECK_CONNECTION, DownloadError, describe_failure
from src.core.recipe_base import ScrapeError


def explain_lookup(e: Exception) -> str:
    """describe_failure() for what it has a sentence for. It takes any other
    OSError for the drive's, which a lookup never touches, and repeats the text
    of the rest, which for a recipe that tripped over a changed page is
    Python's."""
    errors = requests.exceptions
    if isinstance(e, (ScrapeError, DownloadError, errors.ConnectionError, errors.Timeout,
                      errors.HTTPError, errors.TooManyRedirects)):
        return describe_failure(e)
    if (isinstance(e, errors.ChunkedEncodingError)
            or isinstance(e, OSError) and not isinstance(e, errors.RequestException)):
        return f"Could not reach the mirror. {CHECK_CONNECTION}"
    return "Could not read the project's download page."
