"""Print the OpenAPI schema; `backend/openapi.json` is exactly this output."""

import json

from competitorpulse.api.app import openapi_schema


def main() -> None:
    print(json.dumps(openapi_schema(), sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
