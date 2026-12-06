from contextlib import redirect_stderr
import csv
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from scripts import scrape_ito as ito
from scripts import scrape_ito_messengers as messengers


REFERENCE = ''',\ufeff,,
,"\n\t",,
نام پیام‌رسان,IP,IP Network,نام دامنه
نوا,85.185.53.30/32,85.185.53.30/32,"nava.im, navaphone.ir"
گپ,77.238.120.224/27,77.238.120.224/27,gap.im
گپ,77.238.120.225/27,77.238.120.224/27,gap.im
آی گپ,89.45.51.98/32,89.45.51.98/32,igap.net
ایتا,2.189.58.0/24,2.189.58.0/24,
,"\n",,
'''


class MessengerTests(unittest.TestCase):
    def test_expanded_queries_include_long_name_reference_and_dns_seeds(self):
        catalog = [{'name': 'سروش پلاس', 'aliases': ['سروش‌پلاس', 'Soroush'],
                    'status': 'current-source', 'sources': ['https://soroushplus.com/']}]
        reference = messengers.parse_reference(REFERENCE)
        reference.append({'name': 'سروش پلاس', 'network': '185.60.136.0/24', 'ip': ''})
        dns = [{'name': 'سروش پلاس', 'addresses': ['192.0.2.10', '192.0.2.11']}]
        names, queries = messengers.build_queries(reference, catalog, dns)
        values = {(query['field'], query['value']) for query in queries}
        self.assertIn('سروش‌پلاس', names)
        self.assertIn(('WebsiteName', 'Soroush'), values)
        self.assertIn(('IP', '185.60.136.'), values)
        self.assertIn(('IP', '192.0.2.'), values)
        self.assertEqual(len(values), len(queries))

    def test_dns_skips_historical_domains_and_records_failures(self):
        catalog = [
            {'name': 'old', 'status': 'historical', 'domains': ['old.invalid'], 'sources': []},
            {'name': 'current', 'status': 'current-source',
             'domains': ['current.invalid', 'failed.invalid'], 'sources': ['https://example.com/']},
        ]
        with patch.object(messengers.socket, 'getaddrinfo', side_effect=[
                [(2, 1, 6, '', ('192.0.2.10', 443))], OSError('DNS unavailable')]) as lookup:
            with redirect_stderr(io.StringIO()):
                observations = messengers.discover_dns(catalog)
        self.assertEqual(lookup.call_count, 2)
        self.assertEqual(observations[0]['addresses'], ['192.0.2.10'])
        self.assertIn('observed_at', observations[0])
        self.assertEqual(observations[1]['addresses'], [])
        self.assertIn('error', observations[1])

    def test_reference_preamble_names_and_short_name_ip_seeds(self):
        reference = messengers.parse_reference(REFERENCE)
        names, queries = messengers.build_queries(reference)
        self.assertTrue({'ایتا', 'بله', 'آیگپ', 'گپ', 'روبیکا', 'سروش', 'شاد', 'نوا', 'آی گپ'} <= set(names))
        values = {(query['field'], query['value']) for query in queries}
        self.assertIn(('WebsiteName', 'بله'), values)
        self.assertIn(('IP', '77.238.120.'), values)
        self.assertNotIn(('WebsiteName', 'گپ'), values)
        self.assertEqual(sum(query['value'] == '77.238.120.' for query in queries), 1)
        self.assertTrue(all(len(query['value']) >= 3 for query in queries))

    def test_wrong_reference_schema_is_rejected(self):
        with self.assertRaises(ValueError):
            messengers.parse_reference('Name,Address\nexample,127.0.0.1\n')

    def test_messenger_form_uses_inner_token_correct_fields_and_optional_url(self):
        session = Mock()
        form = Mock(status_code=200, url=ito.MESSENGER_SOURCE.url, content=b'''
            <form action="/Page/GetIPListMessenger">
              <input name="__RequestVerificationToken" value="outer">
              <div id="searchBox"><input name="__RequestVerificationToken" value="inner"></div>
              <img id="imgcpatcha" src="/captcha">
            </form>''')
        session.get.side_effect = [form, Mock(status_code=200, content=b'image')]
        response = Mock(status_code=200)
        row = dict.fromkeys(ito.MESSENGER_SOURCE.fields, '')
        row.update(WebsiteName='ایتا', IP='192.0.2.1/32', IPNetwork='192.0.2.1/32')
        response.json.return_value = {'Success': True, 'Data': {'Result': [row], 'TotalCount': 1}}
        session.post.return_value = response
        with TemporaryDirectory() as directory, redirect_stderr(io.StringIO()):
            with patch.object(ito.requests, 'Session') as factory, patch.object(ito, 'read_captcha', return_value='12345'):
                factory.return_value.__enter__.return_value = session
                rows = list(ito.scrape_pages('ایتا', '', Path(directory), source=ito.MESSENGER_SOURCE))
        self.assertEqual(rows, [row])
        self.assertEqual(session.get.call_args_list[0].args[0], ito.MESSENGER_SOURCE.url)
        data = session.post.call_args.kwargs['data']
        self.assertEqual(data['__RequestVerificationToken'], 'inner')
        self.assertEqual(data['WebsiteName'], 'ایتا')
        self.assertEqual(data['IP'], '')
        self.assertNotIn('IPSubnet', data)
        self.assertNotIn('WebsiteURL', data)

    def test_export_contains_only_live_rows_and_preserves_shared_ips(self):
        live = [
            {'WebsiteName': 'ایتا', 'IP': '192.0.2.0/24', 'IPNetwork': '192.0.2.0/24',
             'ApproveDate': '1405/01/01', 'LastTaskDate': '1405/01/15'},
            {'WebsiteName': 'بله', 'IP': '192.0.2.0/24', 'IPNetwork': '192.0.2.0/24',
             'ApproveDate': '1405/01/01', 'LastTaskDate': '1405/01/15'},
        ]
        with TemporaryDirectory() as directory, redirect_stderr(io.StringIO()):
            output = Path(directory) / 'ito-messengers.csv'
            with patch.object(messengers, 'fetch_reference', return_value=REFERENCE), \
                    patch.object(messengers, 'discover_dns', return_value=[
                        {'name': 'سروش پلاس', 'addresses': ['198.51.100.10']} ]):
                with patch.object(ito, 'scrape_pages', side_effect=lambda *a, **k: (row for row in live)):
                    messengers.export(output, workers=8)
            with output.open(encoding='utf-8-sig', newline='') as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual(len(rows), 2)
            self.assertEqual({row['WebsiteName'] for row in rows}, {'ایتا', 'بله'})
            self.assertFalse(any(row['IP'].startswith('85.185') for row in rows))
            self.assertFalse(any(row['IP'].startswith('198.51.100') for row in rows))
            self.assertTrue(all(row['WebsiteURL'] == '' for row in rows))
            manifest = json.loads(output.with_suffix('.queries.json').read_text(encoding='utf-8'))
            self.assertTrue(manifest['complete'])
            self.assertTrue(all(query['status'] == 'complete' for query in manifest['queries']))
            self.assertEqual(set(manifest['found_names']), {'ایتا', 'بله'})
            self.assertIn('روبیکا', manifest['names_without_records'])

    def test_failed_query_keeps_previous_csv_and_marks_manifest(self):
        with TemporaryDirectory() as directory, redirect_stderr(io.StringIO()):
            output = Path(directory) / 'ito-messengers.csv'
            output.write_bytes(b'previous export')
            with patch.object(messengers, 'fetch_reference', return_value=REFERENCE), \
                    patch.object(messengers, 'discover_dns', return_value=[]):
                with patch.object(ito, 'scrape_pages', side_effect=ValueError('CAPTCHA failed')):
                    with self.assertRaisesRegex(ValueError, 'CAPTCHA failed'):
                        messengers.export(output)
            self.assertEqual(output.read_bytes(), b'previous export')
            manifest = json.loads(output.with_suffix('.queries.json').read_text(encoding='utf-8'))
            self.assertFalse(manifest['complete'])
            self.assertEqual(manifest['queries'][0]['status'], 'failed')


if __name__ == '__main__':
    unittest.main()
