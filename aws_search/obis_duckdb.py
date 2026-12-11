"""OBIS occurrence retrieval through the OBIS API.

The public function names and arguments are kept compatible with the previous
DuckDB implementation so the pipeline import/call site does not need to change.
"""

import logging
import random
import time

import pandas as pd
import requests

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

OBIS_OCCURRENCE_URL = "https://api.obis.org/v3/occurrence"
OUTPUT_COLUMNS = [
    "scientificName",
    "decimalLatitude",
    "decimalLongitude",
    "eventDate",
    "basisOfRecord",
    "occurrence_id",
]
API_FIELDS = "id,scientificName,decimalLatitude,decimalLongitude,eventDate,basisOfRecord"


def _get_dataset_occurrences(session, dataset_id, aphia_id, limit_per_dataset):
    params = {
        "taxonid": int(aphia_id),
        "datasetid": str(dataset_id),
        "size": int(limit_per_dataset),
        "fields": API_FIELDS,
        # Match the current Parquet query, which does not exclude either type.
        "absence": "include",
        "dropped": "include",
    }

    # One retry for transient connection/server errors. A bounded timeout
    # prevents a single request from blocking the whole retrieval indefinitely.
    last_error = None
    for attempt in range(2):
        try:
            response = session.get(
                OBIS_OCCURRENCE_URL,
                params=params,
                timeout=(5, 30),  # connect timeout, read timeout (seconds)
            )
            if response.status_code in (429, 500, 502, 503, 504) and attempt == 0:
                logger.warning(
                    "OBIS API returned HTTP %s for dataset %s; retrying once",
                    response.status_code,
                    dataset_id,
                )
                time.sleep(1)
                continue

            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, dict):
                raise ValueError("Unexpected OBIS API response: expected a JSON object")
            if payload.get("error"):
                raise ValueError(f"OBIS API error: {payload['error']}")
            return payload

        except (requests.Timeout, requests.ConnectionError) as exc:
            last_error = exc
            if attempt == 0:
                logger.warning(
                    "Temporary connection error for dataset %s; retrying once: %s",
                    dataset_id,
                    exc,
                )
                time.sleep(1)
                continue
        except (requests.HTTPError, ValueError):
            raise

    raise last_error or RuntimeError(f"OBIS API request failed for dataset {dataset_id}")


def search_obis_species_parallel(
    dataset_ids,
    aphia_id,
    limit_per_dataset,
    sample_size,
    max_workers=8,
):
    """Retrieve up to ``limit_per_dataset`` records per selected OBIS dataset.

    ``max_workers`` remains in the signature for pipeline compatibility. The
    API requests are intentionally sequential, following OBIS guidance not to
    parallelize downloads.
    """
    dataset_ids = list(dataset_ids or [])
    if sample_size is not None and sample_size > 0 and len(dataset_ids) > sample_size:
        dataset_ids = random.sample(dataset_ids, sample_size)

    if not dataset_ids:
        logger.warning("No OBIS datasets to query for AphiaID %s", aphia_id)
        return pd.DataFrame(columns=OUTPUT_COLUMNS)

    logger.info(
        "Starting OBIS API retrieval: %d datasets, AphiaID %s, limit %s records per dataset",
        len(dataset_ids),
        aphia_id,
        limit_per_dataset,
    )
    logger.info(
        "Using sequential API requests (max_workers=%s retained for compatibility)",
        max_workers,
    )

    results = []
    failed_datasets = []
    total_start = time.perf_counter()

    with requests.Session() as session:
        session.headers.update({"User-Agent": "AquaMind/1.0 (OBIS data retrieval)"})

        for index, dataset_id in enumerate(dataset_ids, start=1):
            logger.info("Processing dataset %d/%d: %s", index, len(dataset_ids), dataset_id)
            request_start = time.perf_counter()

            try:
                payload = _get_dataset_occurrences(
                    session,
                    dataset_id,
                    aphia_id,
                    limit_per_dataset,
                )
                records = payload.get("results") or []
                df = pd.DataFrame.from_records(records)

                if not df.empty:
                    if "id" in df.columns:
                        df = df.rename(columns={"id": "occurrence_id"})
                    for column in OUTPUT_COLUMNS:
                        if column not in df.columns:
                            df[column] = pd.NA
                    df = df[OUTPUT_COLUMNS]
                    results.append(df)

                logger.info(
                    "Dataset %s: %d rows | API total: %s | request: %.2fs",
                    dataset_id,
                    len(df),
                    payload.get("total", "unknown"),
                    time.perf_counter() - request_start,
                )

            except Exception:
                failed_datasets.append(dataset_id)
                logger.exception("OBIS API query failed for dataset %s", dataset_id)

    total_rows = sum(len(df) for df in results)
    logger.info(
        "OBIS API retrieval finished: %d/%d datasets succeeded, %d rows, %.2fs total",
        len(dataset_ids) - len(failed_datasets),
        len(dataset_ids),
        total_rows,
        time.perf_counter() - total_start,
    )

    if failed_datasets and not results:
        raise RuntimeError(
            f"All {len(failed_datasets)} OBIS API dataset requests failed; "
            "see the preceding logs for details."
        )

    if failed_datasets:
        logger.warning(
            "Partial OBIS result: %d datasets failed: %s",
            len(failed_datasets),
            ", ".join(failed_datasets),
        )

    if not results:
        return pd.DataFrame(columns=OUTPUT_COLUMNS)

    return pd.concat(results, ignore_index=True)


# Newer pipeline versions may import this name; retain both interfaces.
search_obis_species = search_obis_species_parallel
