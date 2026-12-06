"""Export fresh ITO messenger records using names and reference IP search seeds."""

import argparse
from contextlib import closing
import csv
from datetime import datetime, timezone
import hashlib
from ipaddress import ip_network
import io
import json
import socket
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
import unicodedata

import requests

if __package__:
    from . import scrape_ito as ito
else:
    import scrape_ito as ito


REFERENCE_URL = "https://raw.githubusercontent.com/Chocolate4U/ito.gov.ir-Mirror/main/data/Messengers.csv"
DEFAULT_NAMES = ("ایتا", "بله", "آیگپ", "گپ", "روبیکا", "سروش", "شاد")
CSV_FIELDS = ("WebsiteName", "IP", "IPNetwork", "WebsiteURL", "ApproveDate", "LastTaskDate")
DEFAULT_OUTPUT = Path(__file__).resolve().parents[1] / "ito-messengers.csv"
CATALOG_PATH = Path(__file__).with_name("ito-messenger-catalog.json")


def clean_name(name):
    return " ".join(unicodedata.normalize("NFKC", name).strip("\ufeff \r\n\t").split())


def name_key(name):
    return clean_name(name).translate(str.maketrans("يك", "یک")).replace(" ", "").replace("\u200c", "")


def parse_reference(text):
    rows = iter(csv.reader(io.StringIO(text)))
    for row in rows:
        if (len(row) >= 4 and name_key(row[0]) == name_key("نام پیام‌رسان")
                and row[1:3] == ["IP", "IP Network"]):
            break
    else:
        raise ValueError("Messenger reference is missing the expected CSV header.")
    records = []
    for row in rows:
        if not row or not clean_name(row[0]):
            continue
        if len(row) < 4:
            raise ValueError("Messenger reference contains an incomplete record.")
        name, ip, network, domain = row[:4]
        ip_network(network.strip() or ip.strip(), strict=False)
        records.append({"name": clean_name(name), "ip": ip.strip(),
                        "network": network.strip(), "domain": domain.strip()})
    if not records:
        raise ValueError("Messenger reference contains no records.")
    return records


def discover_dns(catalog):
    """Resolve verified current domains as search seeds, never as export rows."""
    observations = []
    for service in catalog:
        if service["status"] != "current-source":
            continue
        for domain in service.get("domains", []):
            observation = {"name": service["name"], "domain": domain,
                           "sources": service["sources"],
                           "observed_at": datetime.now(timezone.utc).isoformat()}
            try:
                addresses = socket.getaddrinfo(domain, 443, socket.AF_INET, socket.SOCK_STREAM)
                observation["addresses"] = sorted({address[4][0] for address in addresses})
            except OSError as error:
                observation.update(addresses=[], error=str(error))
                ito.log(f"DNS seed unavailable: {domain}: {error}")
            observations.append(observation)
    return observations


def ip_seed(value):
    network = ip_network(value, strict=False)
    # IP filtering is substring matching, not CIDR containment. Never expand
    # address ranges or treat a reference/DNS address as an approved ITO row.
    return (str(network.network_address).rsplit(".", 1)[0] + "."
            if network.version == 4 else str(network))


def build_queries(reference, catalog=(), dns=()):
    names = sorted({*DEFAULT_NAMES, *(record["name"] for record in reference),
                    *(alias for service in catalog for alias in
                      [service["name"], *service.get("aliases", [])])})
    queries, seen = [], set()
    for name in names:
        if len(name) >= 3:
            candidates = [("WebsiteName", name, "name")]
        else:
            candidates = []
        for record in reference:
            if name_key(record["name"]) == name_key(name):
                candidates.append(("IP", ip_seed(record["network"] or record["ip"]),
                                   "reference IP seed"))
        for observation in dns:
            if name_key(observation["name"]) == name_key(name):
                candidates.extend(("IP", ip_seed(address), "official-domain DNS seed")
                                  for address in observation["addresses"])
        if not candidates:
            raise ValueError(f"Name {name!r} is too short and has no IP seed.")
        for field, value, reason in candidates:
            if (field, value) in seen:
                continue
            seen.add((field, value))
            queries.append({"name": name, "field": field, "value": value, "reason": reason})
    return names, queries


def fetch_reference():
    with requests.Session() as session:
        response = ito.request_with_rate_limit(session.get, REFERENCE_URL, timeout=ito.TIMEOUT)
        return response.content.decode("utf-8-sig")


def _replace_bytes(path, data):
    path = Path(path)
    temporary = None
    try:
        with NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(data)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def export(output=DEFAULT_OUTPUT, *, workers=8, manual_captcha=False):
    if workers < 1:
        raise ValueError("Workers must be positive.")
    output = Path(output)
    reference_text = fetch_reference()
    catalog = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))["services"]
    dns = discover_dns(catalog)
    names, queries = build_queries(parse_reference(reference_text), catalog, dns)
    manifest = {
        "reference_url": REFERENCE_URL,
        "reference_text_sha256": hashlib.sha256(reference_text.encode("utf-8")).hexdigest(),
        "source_url": ito.MESSENGER_SOURCE.url,
        "started_at": datetime.now(timezone.utc).isoformat(),
        "complete": False, "names": names,
        "coverage": "Sourced names, aliases, reference and DNS IP seeds; not an exhaustive registry. DNS and reference data are not approval evidence.",
        "catalog": catalog, "dns_observations": dns,
        "queries": [dict(query, id=f"query-{index:03d}", status="pending")
                    for index, query in enumerate(queries, 1)],
    }
    plan_path = output.with_suffix(".queries.json")

    def save_plan():
        _replace_bytes(plan_path, (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))

    save_plan()
    records = {}
    with TemporaryDirectory(prefix="ito-messengers-") as temporary:
        for query in manifest["queries"]:
            ito.log(f"{query['id']}: {query['name']} / {query['field']}={query['value']!r}")
            query["row_count"] = 0
            matched_names = set()
            before = len(records)
            try:
                with TemporaryDirectory(prefix=query["id"] + "-", dir=temporary) as directory:
                    with closing(ito.scrape_pages(
                            query["value"] if query["field"] == "WebsiteName" else "",
                            query["value"] if query["field"] == "IP" else "",
                            directory, page_size=50, workers=workers, manual_captcha=manual_captcha,
                            rejected_captcha_dir=output.with_suffix(".captchas") / query["id"],
                            source=ito.MESSENGER_SOURCE)) as rows:
                        for row in rows:
                            name = row["WebsiteName"]
                            if not isinstance(name, str) or not clean_name(name):
                                raise ValueError("ITO returned a messenger without a name.")
                            matched_names.add(name)
                            ip = ip_network(row["IP"], strict=False)
                            network = ip_network(row["IPNetwork"], strict=False)
                            key = (name_key(name), str(ip), str(network))
                            record = {field: row.get(field) or "" for field in CSV_FIELDS}
                            previous = records.get(key)
                            rank = (record["ApproveDate"], record["LastTaskDate"])
                            if previous is None or rank > (previous["ApproveDate"], previous["LastTaskDate"]):
                                records[key] = record
                            query["row_count"] += 1
                query.update(status="complete", unique_rows_added=len(records) - before,
                             matched_names=sorted(matched_names))
            except BaseException as error:
                query.update(status="failed", error=str(error) or type(error).__name__)
                save_plan()
                raise
            save_plan()
    if not records:
        raise ValueError("No live messenger records matched; previous CSV was not replaced.")
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=CSV_FIELDS)
    writer.writeheader()
    writer.writerows(records[key] for key in sorted(records))
    _replace_bytes(output, stream.getvalue().encode("utf-8-sig"))
    found_names = sorted({row["WebsiteName"] for row in records.values()})
    found_keys = {name_key(name) for name in found_names}
    manifest["services"] = [dict(service, matched_names=[name for name in found_names
        if name_key(name) in {name_key(alias) for alias in
                             [service["name"], *service.get("aliases", [])]}])
        for service in catalog]
    manifest.update(complete=True, row_count=len(records), found_names=found_names,
                    names_without_records=[name for name in names if name_key(name) not in found_keys],
                    finished_at=datetime.now(timezone.utc).isoformat())
    save_plan()
    ito.log(f"Saved {len(records)} current messenger records to {output}")
    return len(records)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-o", "--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--manual-captcha", action="store_true")
    args = parser.parse_args()
    if args.workers < 1:
        parser.error("--workers must be at least 1")
    try:
        export(args.output, workers=args.workers, manual_captcha=args.manual_captcha)
    except (requests.RequestException, OSError, ValueError, KeyError, TypeError,
            AttributeError, EOFError, KeyboardInterrupt) as error:
        parser.exit(1, f"Messenger export stopped: {error or 'interrupted'}\n")


if __name__ == "__main__":
    main()
