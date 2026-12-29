# Domain data attribution

[Iran Split Tunneling](https://github.com/MahdiGraph/iran-split-tunneling)
by Iran Split Tunneling contributors is licensed under
[Creative Commons Attribution 4.0 International](https://creativecommons.org/licenses/by/4.0/).
See the [dataset license](https://github.com/MahdiGraph/iran-split-tunneling/blob/0042d785d2e93c1ed31db75c87a8bdd8da9809b2/data/LICENSE)
and [original entries](https://github.com/MahdiGraph/iran-split-tunneling/blob/0042d785d2e93c1ed31db75c87a8bdd8da9809b2/data/entries.json).

Iran Hosted Domains selects and normalizes exact hostnames, combines matching
exact and wildcard rules into suffix rules, applies exclusions, removes
duplicates and merges the results with other lists for export. IP ranges and
standalone wildcards are omitted. The repository's MIT license does not
replace the license on the contributed data.

## Automatically updated exact hostnames

We extract bank website hosts from [IranianBanks](https://github.com/mehrnet/IranianBanks)
and .ir domains of Iranian universities from [Hipo](https://github.com/Hipo/university-domains-list).
Both use the MIT license reproduced below. Release notices identify the revisions used.

## Additional exact hostnames

We checked individual hostnames from [Iranian Vue.js Companies](https://github.com/ms-fadaei/iranian-vuejs-companies/tree/a612e835da64b883d86ff2320e8f18f66913d196)
and [APIs made in Iran](https://github.com/MahdiMajidzadeh/APIs-made-in-Iran/tree/d3202931928e9bacc3f08aa9042cbf3fcefeca07)
(MIT notices below), [LordArma](https://lordarma.com/links/),
[Khabar Farsi](https://khabarfarsi.com/farsi-news-site),
[Piperic](https://piperic.com/language/fa) and [Ressis](https://www.ressis.net/essential-websites-during-internet-outages/).
The manual exact rules reflect public DNS answers from Google and Cloudflare
in Iranian [IPdeny](https://www.ipdeny.com/ipblocks/) ranges at review time.
These addresses may belong to a CDN and can change.

## [Upstream MIT notices](https://github.com/MahdiGraph/iran-split-tunneling/blob/0042d785d2e93c1ed31db75c87a8bdd8da9809b2/data/SOURCES.md)

The following copyright notices apply to material adapted from the respective upstream sources.

```text
Copyright (c) 2022 bootmortis
Copyright (c) 2018-2019 V2Ray
Copyright (c) 2014-2025 Hipo
Copyright (c) 2026 MehrNet (https://mehrnet.com)
Copyright (c) 2021 Amirhossein Mojiri Foroushani
Copyright (c) 2022 Mohammad Saleh Fadaei
Copyright (c) 2017 Hamed Saeedifard

MIT License

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

[mehrnet/IranianBanks](https://github.com/mehrnet/IranianBanks/blob/eaaa56ee8a9a777271bc375df100182aab44558d/data/banks.json) (MIT)

    MIT License

    Copyright (c) 2026 MehrNet (https://mehrnet.com)

[Hipo/university-domains-list](https://github.com/Hipo/university-domains-list/blob/94335f0f991e4e5ec75afc73dbf206536d598ee7/world_universities_and_domains.json) (MIT)

    The MIT License (MIT)

    Copyright (c) 2014-2025 Hipo
