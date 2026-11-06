import argparse
import logging
import os

from pymongo import MongoClient, UpdateOne
from pymongo.errors import PyMongoError

from .normalization import ADAPTERS, InvalidVacancy, normalize_vacancy


_LOG = logging.getLogger(__name__)
_BATCH_SIZE = 500
_KEY_FIELDS = ("source", "external_id")


def _upsert(vacancy):
    key = {field: vacancy[field] for field in _KEY_FIELDS}
    # Keep a newer snapshot if another run already processed it. $literal
    # keeps source text (such as a title starting with "$") out of expressions.
    update = {
        "$replaceWith": {
            "$cond": [
                {"$lte": [{"$ifNull": ["$fetched_at", None]}, vacancy["fetched_at"]]},
                {"$mergeObjects": ["$$ROOT", {"$literal": vacancy}]},
                "$$ROOT",
            ]
        }
    }
    return UpdateOne(key, [update], upsert=True)


def process(database, source=None, *, dry_run=False):
    raw = database["vacancies"]
    target = database["normalized_vacancies"]
    if not dry_run:
        target.create_index([(field, 1) for field in _KEY_FIELDS], unique=True)

    query = {"source": source if source else {"$in": list(ADAPTERS)}}
    projection = {field: 1 for field in ("source", "external_id", "fetched_at", "payload")}
    count = invalid = 0
    batch = []
    with raw.find(query, projection).batch_size(_BATCH_SIZE) as cursor:
        for document in cursor:
            try:
                vacancy = normalize_vacancy(document)
            except InvalidVacancy as error:
                invalid += 1
                _LOG.warning("Skipping raw document %s: %s", document.get("_id"), error)
                continue
            count += 1
            if not dry_run:
                batch.append(_upsert(vacancy))
                if len(batch) == _BATCH_SIZE:
                    target.bulk_write(batch, ordered=False)
                    batch.clear()

    if batch:
        target.bulk_write(batch, ordered=False)
    return count, invalid


def main(argv=None):
    parser = argparse.ArgumentParser(description="Normalize vacancies stored by the scraper.")
    parser.add_argument("--source", choices=ADAPTERS, help="Process only this source.")
    parser.add_argument("--dry-run", action="store_true", help="Normalize without writing to MongoDB.")
    args = parser.parse_args(argv)
    uri = os.environ.get("MONGO_URI")
    if not uri:
        parser.error("set MONGO_URI before running the processor")

    options = {"serverSelectionTimeoutMS": 5000}
    for variable, option in (
        ("MONGO_TLS_CA_FILE", "tlsCAFile"),
        ("MONGO_TLS_CERT_KEY_FILE", "tlsCertificateKeyFile"),
    ):
        if value := os.environ.get(variable):
            options[option] = value
            options["tls"] = True

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        with MongoClient(uri, **options) as client:
            name = os.environ.get("MONGO_DATABASE")
            database = client[name] if name else client.get_default_database("job_skill_analytics")
            count, invalid = process(database, args.source, dry_run=args.dry_run)
    except (PyMongoError, OSError, ValueError) as error:
        # Driver errors can include the URI or raw document; report the
        # exception type and server error code without dumping either.
        _LOG.error(
            "MongoDB operation failed: %s (code=%s)",
            type(error).__name__,
            getattr(error, "code", None),
        )
        return 1

    mode = "dry run" if args.dry_run else "write"
    _LOG.info("%s: normalized=%d, invalid=%d", mode, count, invalid)
    return 1 if invalid else 0


if __name__ == "__main__":
    raise SystemExit(main())
