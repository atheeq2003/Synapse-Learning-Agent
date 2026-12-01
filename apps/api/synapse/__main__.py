"""Run the API: `python -m synapse`."""

import sys

import uvicorn

from synapse.http.app import create_app
from synapse.platform.settings import SettingsError, load_settings


def main() -> int:
    try:
        settings = load_settings()
    except SettingsError as error:
        print(error, file=sys.stderr)
        return 1
    # Logging is ours (JSON via structlog); uvicorn's access log would repeat `http_request`.
    uvicorn.run(
        create_app(settings), host="127.0.0.1", port=8000, access_log=False, log_config=None
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
