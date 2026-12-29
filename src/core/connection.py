"""Whether this computer has a connection to the internet at all."""
import requests

from src.core.downloader import is_offline_error
from src.core.logger import log

# Asked at every start anyway, for newer definitions.
PROBE_URL = "https://github.com/"
PROBE_SECONDS = 5


def is_online() -> bool:
    """Ask one server that is always there. Any answer will do. Blocks for
    some seconds at worst, so not on the UI thread."""
    try:
        requests.head(PROBE_URL, timeout=PROBE_SECONDS)
    except requests.RequestException as e:
        log.info(f"No answer from {PROBE_URL}: {e}")
        return not is_offline_error(e)
    return True
