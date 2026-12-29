from pathlib import Path

ads_url = "https://raw.githubusercontent.com/nimasaj/uBOPa/master/uBOPa_Pihole.txt"
v2fly_archive_url = "https://github.com/v2fly/domain-list-community/archive/refs/heads/master.zip"
enamad_url = "https://raw.githubusercontent.com/bootmortis/enamad-mirror/main/out/domains.csv"
# https://directory.iwmf.ir
iwmf_url = "https://raw.githubusercontent.com/Chocolate4U/iwmf.ir-Mirror/main/data/iwmf.csv"
# Review data/LICENSE and data/SOURCES.md when updating this revision.
mahdigraph_url = (
    "https://raw.githubusercontent.com/MahdiGraph/iran-split-tunneling/"
    "0042d785d2e93c1ed31db75c87a8bdd8da9809b2/data/entries.json"
)

# input files
ito_websites_path = Path(__file__).resolve().parents[1] / "ito-websites.csv"
enamad_websites_path = Path(__file__).resolve().parents[1] / "enamad-websites.csv"
adsl_tci_file_path = "src/data/adsl_tci.txt"
IRAN_TLDS = tuple(Path(__file__).with_name("data").joinpath("tld_ir.txt").read_text(encoding="utf-8").split())

# Output files
ad_domains_path = "output/ads.txt"
ir_domains_path = "output/ir_domains.txt"
other_domains_path = "output/other_domains.txt"
all_domains_path = "output/domains.txt"
qv2ray_schema_path = "output/qv2ray_schema.json"
shadowrocket_path = "output/shadowrocket.conf"
clash_path_text_other = "output/clash_rules_other.txt"
clash_path_text_ads = "output/clash_rules_ads.txt"
clash_path_yaml_other = "output/clash_rules_other.yaml"
clash_path_yaml_ads = "output/clash_rules_ads.yaml"
surge_ruleset_path_other = "output/surge_ruleset_other.txt"
surge_ruleset_path_ads = "output/surge_ruleset_ads.txt"
surge_domainset_path_other = "output/surge_domainset_other.txt"
surge_domainset_path_ads = "output/surge_domainset_ads.txt"
hysteria_client_path = "output/hysteria_client.acl"
hysteria_server_path = "output/hysteria_server.acl"
switchy_omega_path = "output/switchy_omega.sorl"
fortinet_domainset_path_other = "output/fortinet_domainset_other.txt"
fortinet_domainset_path_ads = "output/fortinet_domainset_ads.txt"
