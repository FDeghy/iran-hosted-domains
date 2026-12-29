import re
import shutil
from collections.abc import Iterable
from itertools import chain
from pathlib import Path

import constants as consts
import create_config
import get_domians
import utils
from data.custom_domains import custom_domains


def apply_custom_exclusions(domains: set[str]) -> set[str]:
    excluded = set(custom_domains["remove"]) | set(custom_domains["proxy"])
    fragments = custom_domains["remove_contain"]
    patterns = [re.compile(pattern) for pattern in custom_domains["remove_regex"]]
    return {
        domain
        for domain in domains - excluded
        if not any(fragment in domain for fragment in fragments)
        and not any(pattern.match(domain) for pattern in patterns)
    }


def collect_and_clean_domains(
    *sources: Iterable[str],
    excluded_domains: set[str],
    suffix_domains: Iterable[str] = (),
) -> list[str]:
    hostnames = {
        hostname
        for entry in chain.from_iterable(sources)
        if (hostname := utils.domain_hostname(entry))
    }
    domains = {
        domain
        for hostname in hostnames
        if (domain := utils.extract_registered_domain(hostname))
    }
    domains.difference_update(excluded_domains)
    # A domain can belong to multiple V2Fly categories, including category-ir.
    domains.update(suffix_domains)
    return sorted(apply_custom_exclusions(domains) | set(custom_domains["direct"]))


def write_geosite_rules(path: str, suffix_domains: list[str], exact_domains: list[str]) -> None:
    rules = [*suffix_domains, *(f"full:{domain}" for domain in exact_domains)]
    utils.save_to_file(path, "\n".join(rules))


def main() -> None:
    v2fly = get_domians.v2fly()
    mg_suffix, mg_exact = get_domians.mahdigraph()
    ad_domains = get_domians.ads()
    suffix_domains = collect_and_clean_domains(
        get_domians.ito_websites(),
        get_domians.enamad(),
        get_domians.iwmf(),
        get_domians.adsl_tci(),
        excluded_domains=v2fly.excluded_domains,
        suffix_domains=v2fly.suffix_domains | (mg_suffix - v2fly.excluded_domains),
    )
    exact_domains = apply_custom_exclusions(
        v2fly.exact_domains | ((mg_exact | set(custom_domains["direct_exact"])) - v2fly.excluded_domains)
    )
    exact_domains.difference_update(suffix_domains)

    ir_suffix_domains = [domain for domain in suffix_domains if utils.is_ir(domain)]
    other_suffix_domains = [domain for domain in suffix_domains if not utils.is_ir(domain)]
    ir_exact_domains = sorted(domain for domain in exact_domains if utils.is_ir(domain))
    other_exact_domains = sorted(exact_domains.difference(ir_exact_domains))

    Path("output").mkdir(exist_ok=True)
    shutil.copyfile(Path(__file__).resolve().parents[1] / "NOTICE.md", "output/NOTICE.md")
    utils.save_to_file(consts.ad_domains_path, "\n".join(ad_domains))
    write_geosite_rules(consts.ir_domains_path, ir_suffix_domains, ir_exact_domains)
    write_geosite_rules(consts.other_domains_path, other_suffix_domains, other_exact_domains)
    utils.save_to_file(consts.all_domains_path, "\n".join(sorted(exact_domains.union(suffix_domains))))

    create_config.qv2ray(
        other_suffix_domains, other_exact_domains, sorted(custom_domains["proxy"]), ad_domains
    )
    create_config.shadowrocket(other_suffix_domains, other_exact_domains, ad_domains)
    create_config.clash(other_suffix_domains, other_exact_domains, ad_domains)
    create_config.surge(other_suffix_domains, other_exact_domains, ad_domains)
    create_config.hysteria(other_suffix_domains, other_exact_domains, ad_domains)
    create_config.switchy_omega(other_suffix_domains, other_exact_domains)
    create_config.fortinet(other_suffix_domains, other_exact_domains, ad_domains)


if __name__ == "__main__":
    main()
