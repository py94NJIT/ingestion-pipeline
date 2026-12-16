import time
import logging
import requests

logger = logging.getLogger("pipeline.readers.api")


def extract_manga_by_genre(
    genre_id: int,
    max_pages: int = 2,
    timeout: tuple[int, int] = (5, 10),
    max_retries: int = 3,
) -> list[dict]:
    """Queries Tenrai (Jikan-compatible) API endpoints across sequential pages."""
    base_url = "https://api.tenrai.org/v1/manga"
    all_manga_records = []

    headers = {
        "User-Agent": "IngestionPipeline/1.0 (Portfolio ETL Demo)",
        "Accept": "application/json",
    }
    params = {
        "genres": genre_id,
        "order_by": "score",
        "sort": "desc",
        "page": 1,
    }
    retries = 0

    while params["page"] <= max_pages:
        logger.info(f"Fetching Manga API Page {params['page']}...")
        try:
            response = requests.get(
                base_url, params=params, headers=headers, timeout=timeout
            )
        except requests.RequestException as exc:
            logger.error(
                f"Network/timeout error on page {params['page']} (non-blocking): {exc}"
            )
            break

        if response.status_code == 429:
            retries += 1
            if retries > max_retries:
                logger.error(
                    f"Rate limit exceeded {max_retries} retries on page {params['page']}. Aborting source."
                )
                break
            retry_after = response.headers.get("Retry-After")
            backoff = int(retry_after) if retry_after and retry_after.isdigit() else 2 ** retries
            logger.warning(
                f"Rate limit hit! Throttling stream for {backoff}s (retry {retries}/{max_retries})..."
            )
            time.sleep(backoff)
            continue

        if response.status_code != 200:
            logger.error(
                f"API Error on page {params['page']}: Status {response.status_code}"
            )
            break

        try:
            payload = response.json()
        except ValueError as exc:
            logger.error(f"Invalid JSON payload on page {params['page']}: {exc}")
            break

        retries = 0
        page_data = payload.get("data", [])

        if not page_data:
            break

        all_manga_records.extend(page_data)

        pagination = payload.get("pagination", {})
        if not pagination.get("has_next_page", False):
            break

        params["page"] += 1
        time.sleep(0.5)  # Safe spacing well within Tenrai's 4 req/sec limit

    return all_manga_records