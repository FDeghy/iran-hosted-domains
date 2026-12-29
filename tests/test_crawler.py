import io
import json
import sys
import unittest
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import get_domians
import main
import utils


class CrawlerTests(unittest.TestCase):
    def test_ito_reads_the_scraper_csv(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "ito-websites.csv"
            path.write_text(
                "WebsiteURL,IP,IPNetwork,ApproveDate,LastTaskDate\n"
                "https://www.example.ir/path,192.0.2.1,192.0.2.0/24,,\n"
                ",192.0.2.2,192.0.2.0/24,,\n",
                encoding="utf-8-sig",
            )
            with patch.object(get_domians.consts, "ito_websites_path", path):
                self.assertEqual(get_domians.ito_websites(), {"https://www.example.ir/path"})

    def test_ito_warns_when_the_first_export_has_not_been_published(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "ito-websites.csv"
            with patch.object(get_domians.consts, "ito_websites_path", path), self.assertLogs():
                self.assertEqual(get_domians.ito_websites(), set())

    def test_enamad_reads_root_export_with_quoted_fields_and_short_rows(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "enamad-websites.csv"
            path.write_text(
                'persian_name,domain_address\n"Shop, Ltd",shop.co.ir\nIncomplete\n',
                encoding="utf-8-sig",
            )
            with patch.object(get_domians.consts, "enamad_websites_path", path), \
                 patch.object(get_domians, "fetch", side_effect=AssertionError("Unexpected mirror request")):
                self.assertEqual(get_domians.enamad(), {"shop.co.ir"})

    def test_enamad_uses_mirror_when_local_export_is_missing(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "enamad-websites.csv"
            data = b'id,name,domain\n1,Shop,mirror.example.ir\n2,Incomplete\n'
            with patch.object(get_domians.consts, "enamad_websites_path", path), \
                 patch.object(get_domians, "fetch", return_value=data) as fetch, self.assertLogs():
                self.assertEqual(get_domians.enamad(), {"mirror.example.ir"})
            fetch.assert_called_once_with(
                "https://raw.githubusercontent.com/bootmortis/enamad-mirror/main/out/domains.csv")

    def test_mahdigraph_only_combines_paired_wildcards(self):
        entries = [
            {"type": "wildcard", "match": "subdomains", "value": "*.bank-melli.ir"},
            {"type": "domain", "match": "exact", "value": "Bank-Melli.ir"},
            {"type": "domain", "match": "exact", "value": "pay.example.com"},
            {"type": "wildcard", "match": "subdomains", "value": "*.example.com"},
            {"type": "ipv4_cidr", "match": "cidr", "value": "192.0.2.0/24"},
            {"type": "domain", "match": "exact", "value": "invalid.com/path"},
        ]
        data = json.dumps({"schema_version": 1, "entries": entries})
        self.assertEqual(get_domians.parse_mahdigraph(data), ({"bank-melli.ir"}, {"pay.example.com"}))

    def test_latest_rules_refresh_data_and_credits_together(self):
        root = Path(__file__).resolve().parents[1]
        license_text = (root / "LICENSE").read_text(encoding="utf-8")
        dataset_license = (root / "src/data/mahdigraph-license.txt").read_text(encoding="utf-8")

        def snapshot(repo, files):
            output = io.BytesIO()
            with zipfile.ZipFile(output, "w") as archive:
                archive.comment = revision.encode()
                for path, content in files.items():
                    archive.writestr(f"{repo.split('/')[1]}-HEAD/{path}", content)
            return output.getvalue()

        for label in ("a", "b"):
            revision = label * 40
            archives = {
                main.consts.mahdigraph_repo: {
                    "data/LICENSE": dataset_license,
                    "data/SOURCES.md": "### Upstream MIT notices\nNew credit\n" + license_text,
                    "data/entries.json": json.dumps({"schema_version": 1, "entries": [
                        {"type": "domain", "match": "exact", "value": f"{label}.ir"}
                    ]}),
                },
                main.consts.banks_repo: {
                    "LICENSE": license_text,
                    "data/banks.json": '[{"website":"https://pay.bank.example/path"}]',
                },
                main.consts.universities_repo: {
                    "LICENSE.txt": license_text,
                    "world_universities_and_domains.json": json.dumps([
                        {"alpha_two_code": "IR", "domains": ["school.ac.ir", "school.org"]},
                        {"alpha_two_code": "US", "domains": ["other.ir"]},
                    ]),
                },
            }
            urls = {f"https://codeload.github.com/{repo}/zip/HEAD": snapshot(repo, files)
                    for repo, files in archives.items()}
            with patch.object(get_domians, "fetch", side_effect=urls.__getitem__):
                suffix, exact, notice = get_domians.latest_domain_rules()
            self.assertEqual(suffix, set())
            self.assertEqual(exact, {f"{label}.ir", "pay.bank.example", "school.ac.ir"})
            self.assertIn("New credit", notice)
            for repo in archives:
                self.assertIn(f"{repo}/blob/{revision}/", notice)

    def test_changed_dataset_license_stops_publication(self):
        with patch.object(get_domians, "github_snapshot", return_value=("a" * 40, {"data/LICENSE": "changed"})):
            with self.assertRaisesRegex(ValueError, "license"):
                get_domians.latest_domain_rules()

    def test_main_exports_exact_rules_without_widening_them(self):
        rules = get_domians.V2FlyDomains(
            {"suffix.example.com"},
            {"ir-host.ir", "only.example.com"},
            {"suffix.example.com", "only.example.com", "example.com", "example.net"},
        )
        with (
            patch.multiple(
                get_domians,
                v2fly=Mock(return_value=rules),
                latest_domain_rules=Mock(return_value=(
                    {"bank-melli.ir", "example.net"}, {"pay.example.ir", "example.com"}, "release credits"
                )),
                ads=Mock(return_value=[]),
                ito_websites=Mock(return_value=["only.example.com", "example.net"]),
                enamad=Mock(return_value=[]),
                iwmf=Mock(return_value=[]),
                adsl_tci=Mock(return_value=[]),
            ),
            patch.dict(main.custom_domains, {"direct": [], "direct_exact": ["api.example.net", "example.net"]}),
            patch("main.Path.mkdir"),
            patch("utils.save_to_file") as save,
        ):
            main.main()

        files = dict(call.args for call in save.call_args_list)
        paths = main.consts
        self.assertEqual(files["output/NOTICE.md"], "release credits")
        self.assertEqual(files[paths.ir_domains_path], "bank-melli.ir\nfull:ir-host.ir\nfull:pay.example.ir")
        self.assertEqual(
            files[paths.other_domains_path], "suffix.example.com\nfull:api.example.net\nfull:only.example.com"
        )
        self.assertEqual(
            files[paths.all_domains_path].splitlines(),
            ["api.example.net", "bank-melli.ir", "ir-host.ir", "only.example.com", "pay.example.ir", "suffix.example.com"],
        )
        direct = json.loads(files[paths.qv2ray_schema_path])["domains"]["direct"]
        self.assertIn("full:only.example.com", direct)
        self.assertIn("full:api.example.net", direct)
        self.assertNotIn("domain:example.net", direct)
        self.assertIn("domain:xn--mgba3a4f16a", direct)
        self.assertIn("only.example.com", files[paths.clash_path_text_other].splitlines())
        self.assertNotIn("+.only.example.com", files[paths.clash_path_text_other])
        self.assertIn("DOMAIN,only.example.com,DIRECT", files[paths.shadowrocket_path])
        self.assertIn("DOMAIN,only.example.com", files[paths.surge_ruleset_path_other])
        self.assertIn("direct domain only.example.com", files[paths.hysteria_client_path])
        self.assertIn("only.example.com", files[paths.switchy_omega_path].splitlines())
        fortinet_rules = files[paths.fortinet_domainset_path_other].splitlines()
        self.assertIn("only.example.com", fortinet_rules)
        self.assertNotIn("*.only.example.com", fortinet_rules)

    def test_adjacent_exclusions_and_manual_override(self):
        with patch.dict(main.custom_domains, {"direct": ["manual.com"]}):
            self.assertEqual(
                main.collect_and_clean_domains(
                    ["first.com", "manual.com", "second.com", "stay.com"],
                    excluded_domains={"first.com", "manual.com", "second.com"},
                ),
                ["manual.com", "stay.com"],
            )

    def test_unicode_and_punycode_iranian_domains(self):
        hostname = utils.domain_hostname("https://www.مثال.ایران/path")
        self.assertTrue(utils.is_ir(hostname))
        self.assertTrue(utils.is_ir("example.xn--mgba3a4f16a"))
        expected = hostname.removeprefix("www.")
        with patch.dict(main.custom_domains, {"direct": []}):
            self.assertEqual(
                main.collect_and_clean_domains(
                    ["https://www.مثال.ایران/path", expected], excluded_domains=set()
                ),
                [expected],
            )

    @patch("get_domians.requests.get")
    def test_v2fly_uses_one_archive_and_preserves_rule_types(self, get):
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as files:
            for name, content in {
                "category-ir": "ir\n include:local @local @-ads # comment\n",
                "local": (
                    "include:category-ir\ndomain:sub.example.ir @local\n"
                    "full:only.example.com @local\nexcluded.example.com @local @ads\n"
                    "ignored.example.com\nregexp:^example$ @local"
                ),
                "other": "full:example.net # comment\ndomain:example.org @tag\n",
            }.items():
                files.writestr(f"domain-list-community-master/data/{name}", content)
        get.return_value = Mock(content=archive.getvalue())

        rules = get_domians.v2fly()

        self.assertEqual(rules.suffix_domains, {"sub.example.ir"})
        self.assertEqual(rules.exact_domains, {"only.example.com"})
        self.assertEqual(rules.excluded_domains, {"example.net", "example.org"})
        get.assert_called_once()
        self.assertIsNotNone(get.call_args.kwargs["timeout"])


if __name__ == "__main__":
    unittest.main()
