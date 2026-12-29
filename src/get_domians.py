import csv
import io
import json
import logging
import re
import textwrap
import zipfile
from collections.abc import Iterator
from pathlib import Path, PurePosixPath
from typing import NamedTuple

import requests

import constants as consts
from utils import domain_hostname

REQUEST_TIMEOUT = (10, 60)
V2FlyRule = tuple[str, str, frozenset[str]]


class V2FlyDomains(NamedTuple):
    suffix_domains: set[str]
    exact_domains: set[str]
    excluded_domains: set[str]


def fetch(url: str) -> bytes:
    response = requests.get(url, timeout=REQUEST_TIMEOUT)
    response.raise_for_status()
    return response.content


def csv_domains(url: str, column: int) -> set[str]:
    source = io.StringIO(fetch(url).decode("utf-8-sig"), newline="")
    rows = csv.reader(source)
    next(rows, None)
    return {row[column].strip() for row in rows if len(row) > column and row[column].strip()}


def local_csv_domains(path: Path, column: str, source_name: str) -> set[str]:
    try:
        with path.open(encoding="utf-8-sig", newline="") as source:
            rows = csv.DictReader(source)
            if column not in (rows.fieldnames or []):
                raise ValueError(f"{path.name} is missing the {column} column")
            return {domain for row in rows if (domain := (row[column] or "").strip())}
    except FileNotFoundError:
        logging.warning("%s is missing. Continuing without %s domains.", path.name, source_name)
        return set()


def ito_websites() -> set[str]:
    return local_csv_domains(consts.ito_websites_path, "WebsiteURL", "ITO")


def enamad() -> set[str]:
    if not consts.enamad_websites_path.exists():
        logging.warning("%s is missing. Using the Enamad mirror.", consts.enamad_websites_path.name)
        return csv_domains(consts.enamad_url, 2)
    return local_csv_domains(consts.enamad_websites_path, "domain_address", "Enamad")


def iwmf() -> set[str]:
    return csv_domains(consts.iwmf_url, 1)


def github_snapshot(repo: str, *paths: str) -> tuple[str, dict[str, str]]:
    # GitHub records the resolved commit in the archive comment.
    data = fetch(f"https://codeload.github.com/{repo}/zip/HEAD")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        revision = archive.comment.decode("ascii")
        if not re.fullmatch(r"[0-9a-f]{40}", revision):
            raise ValueError(f"{repo}: missing Git revision")
        root = repo.split("/")[1] + "-HEAD/"
        files = {path: archive.read(root + path).decode("utf-8-sig") for path in paths}
    return revision, files


def parse_mahdigraph(data: str) -> tuple[set[str], set[str]]:
    dataset = json.loads(data)
    if dataset["schema_version"] != 1:
        raise ValueError("Unsupported MahdiGraph schema")
    exact, wildcards = set(), set()
    for entry in dataset["entries"]:
        rule = entry["type"], entry["match"]
        value = entry["value"]
        if rule == ("domain", "exact"):
            target = exact
        elif rule == ("wildcard", "subdomains") and value.startswith("*."):
            target = wildcards
            value = value[2:]
        else:
            continue
        hostname = domain_hostname(value)
        if hostname and hostname == value.lower().rstrip("."):
            target.add(hostname)

    if not exact:
        raise ValueError("Empty MahdiGraph domain list")
    # A suffix rule also matches the base, so require both permissions.
    return exact & wildcards, exact - wildcards


def latest_domain_rules() -> tuple[set[str], set[str], str]:
    root = Path(__file__).resolve().parents[1]
    notice = (root / "NOTICE.md").read_text(encoding="utf-8")
    repo = consts.mahdigraph_repo
    revision, files = github_snapshot(repo, "data/entries.json", "data/LICENSE", "data/SOURCES.md")
    reviewed = (root / "src/data/mahdigraph-license.txt").read_text(encoding="utf-8")
    if files["data/LICENSE"].split() != reviewed.split():
        raise ValueError("Review changed MahdiGraph dataset license before publishing")
    suffix, exact = parse_mahdigraph(files["data/entries.json"])
    notice = notice.replace(f"{repo}/blob/HEAD/", f"{repo}/blob/{revision}/")
    _, marker, credits = files["data/SOURCES.md"].partition("### Upstream MIT notices")
    if not marker or "Permission is hereby granted" not in credits:
        raise ValueError("Missing MahdiGraph upstream notices")
    if credits.strip() not in notice:
        notice += "\n## Current upstream notices\n\n" + textwrap.indent(credits.strip(), "    ") + "\n"

    terms = (root / "LICENSE").read_text(encoding="utf-8").split("Permission is hereby granted")[1]
    for repo, path, license_path in (
        (consts.banks_repo, "data/banks.json", "LICENSE"),
        (consts.universities_repo, "world_universities_and_domains.json", "LICENSE.txt"),
    ):
        revision, files = github_snapshot(repo, path, license_path)
        header, marker, body = files[license_path].partition("Permission is hereby granted")
        if not marker or body.split() != terms.split() or "Copyright" not in header:
            raise ValueError(f"Review changed license for {repo}")
        rows = json.loads(files[path])
        if repo == consts.banks_repo:
            hosts = {domain_hostname(row["website"]) for row in rows if row.get("website")}
        else:
            hosts = {
                host for row in rows if row["alpha_two_code"] == "IR"
                for value in row["domains"]
                if (host := domain_hostname(value)).endswith(".ir")
            }
        hosts.discard("")
        if not hosts:
            raise ValueError(f"Empty domain list for {repo}")
        exact.update(hosts)
        notice += f"\n[{repo}](https://github.com/{repo}/blob/{revision}/{path}) (MIT)\n\n"
        notice += textwrap.indent(header.strip(), "    ") + "\n"
    return suffix, exact - suffix, notice


def adsl_tci() -> list[str]:
    return Path(consts.adsl_tci_file_path).read_text(encoding="utf-8-sig").splitlines()


def ads() -> list[str]:
    lines = fetch(consts.ads_url).decode("utf-8-sig").splitlines()
    return sorted({domain for line in lines if (domain := domain_hostname(line.split("#", 1)[0]))})


def parse_rules(text: str) -> Iterator[V2FlyRule]:
    for line in text.splitlines():
        fields = line.split("#", 1)[0].split()
        if not fields:
            continue
        kind, separator, value = fields[0].partition(":")
        if not separator:
            kind, value = "domain", kind
        if kind in {"domain", "full", "include"}:
            attributes = frozenset(field[1:] for field in fields[1:] if field.startswith("@"))
            yield kind, value, attributes


def iranian_rules(files: dict[str, list[V2FlyRule]]) -> tuple[set[str], set[str], set[str]]:
    pending = [("category-ir", frozenset(), frozenset())]
    visited = set()
    included_files = set()
    suffix_domains = set()
    exact_domains = set()

    while pending:
        name, required, forbidden = pending.pop()
        state = (name, required, forbidden)
        if state in visited or required & forbidden:
            continue
        visited.add(state)
        included_files.add(name)

        for kind, value, attributes in files[name]:
            if kind == "include":
                include_required = frozenset(tag for tag in attributes if not tag.startswith("-"))
                include_forbidden = frozenset(tag[1:] for tag in attributes if tag.startswith("-"))
                pending.append((value, required | include_required, forbidden | include_forbidden))
            elif required <= attributes and not forbidden & attributes:
                hostname = domain_hostname(value)
                if hostname:
                    target = exact_domains if kind == "full" else suffix_domains
                    target.add(hostname)

    return suffix_domains, exact_domains, included_files


def v2fly() -> V2FlyDomains:
    # Both sides of the filter come from the same revision.
    with zipfile.ZipFile(io.BytesIO(fetch(consts.v2fly_archive_url))) as archive:
        files = {}
        for entry in archive.infolist():
            path = PurePosixPath(entry.filename)
            if not entry.is_dir() and len(path.parts) == 3 and path.parts[1] == "data":
                files[path.name] = list(parse_rules(archive.read(entry).decode("utf-8-sig")))

    suffix_domains, exact_domains, included_files = iranian_rules(files)
    included_files.add("category-ads-ir")
    excluded_domains = {
        hostname
        for name in files.keys() - included_files
        for kind, value, _ in files[name]
        if kind != "include" and (hostname := domain_hostname(value))
    }
    return V2FlyDomains(suffix_domains, exact_domains, excluded_domains)
