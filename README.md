# quietweb

Index of small websites, built from the text on each site. A crawler on a server runs all the time and publishes a new index once a day.

Big search engines often have a small site in their index and still never show it for the words that describe it. A hobby shop whose title is only its own name does not come up for the craft it sells, because hundreds of sites with that craft in the title rank above it. quietweb reads the homepage and a few category or tag pages of each site and keeps the words that set the site apart from the rest, so a search for those words finds it.

[Mojinga](https://github.com/mankidev/mojinga) uses it as one of its search sources.

## Files

The index is published as a [release](https://github.com/mankidev/quietweb/releases/latest). The release title is the number of sites. The last 10 releases are kept.

- `index-<lang>.tsv.gz`: one file per language with at least 2000 sites (`index-tr.tsv.gz`, `index-en.tsv.gz` ...).
- `index-other.tsv.gz`: sites in smaller languages, or with no language found.
- `index-adult.tsv.gz`: 18+ sites from the UT1 list. Lines keep the host, language and keywords, and leave the title and description empty.
- `stats.json`: site counts per file and per crawl status.

These URLs always point to the newest files:

```
https://github.com/mankidev/quietweb/releases/latest/download/index-tr.tsv.gz
https://github.com/mankidev/quietweb/releases/latest/download/stats.json
```

Each line has five tab separated fields:

```
10marifet.org	10marifet - Türkiye'nin en büyük hobi ve el işi sitesi	Gelin siz de eserlerinizi sergileyin ve hobi, el işi, örgü...	tr	amigurumi orgu dantel kece fimo ...
```

1. host, without `www.`
2. page title, up to 90 characters
3. meta description (or the start of the page text), up to 120 characters
4. language from the page's `lang` attribute, `xx` when unknown
5. up to 32 keywords, strongest first

Keywords are lowercase with accents removed (`ı` becomes `i`, `ş` becomes `s`), so a search should fold its words the same way. They are ranked by TF-IDF over the whole index: words in the title, the description and link labels on the homepage count more than words in the body. Words that appear on more than 20% of sites are dropped.

## How sites get in

The crawler starts from the lists in `src/seeds/`:

- `curlie-<lang>.txt`: sites from the [Curlie](https://curlie.org) directory in English, German, French, Spanish, Portuguese, Russian and Turkish
- `manga-tr.txt`: Turkish manga and webtoon readers from the [Keiyoushi](https://github.com/keiyoushi/extensions-source) extension sources

New sites are read in random order, so all languages grow together. Each site it reads adds the outside sites it links to. The 20,000 biggest sites on the [Tranco](https://tranco-list.eu) list are left out, along with social networks, parked domains and placeholder pages. Hosts on the [UT1](https://dsi.ut-capitole.fr/blacklists/) blocklist are skipped before any request is made.

For each site the crawler asks for `robots.txt` first and skips the site if it disallows `/`. Then it fetches the homepage and up to three category, tag or forum pages that `robots.txt` allows. Sites that answer with 403, 429 or 503, sites behind a JavaScript check and sites whose homepage is built by JavaScript are opened once more in headless Chrome. Requests identify themselves as `quietweb/1.0` with a link to this page.

Sites are read again after 30 days, and sites that failed are retried after 90 days.

Once a week `src/ccindex.py` checks for a new [Common Crawl](https://commoncrawl.org) release. It reads the release's columnar URL index, picks the homepage and up to three category or tag pages of each queued site, and downloads only those records with HTTP range requests. A site found there is indexed from the archive copy and the crawler does not visit it. 18+ sites are read only this way: the crawler checks each host against the UT1 list before any request and skips those on it.

## Adding sites

Open a pull request that adds hosts to a file in `src/seeds/`, one per line. A new file works too; its name is stored as the source of those sites.

To keep your site out, disallow `quietweb` or `/` in `robots.txt`. It drops out at its next visit.

## Running it

Needs Python 3.8+ and, for blocked sites, Google Chrome. `src/ccindex.py` also needs `pip install duckdb`.

```
python3 src/crawl.py --state state --repo . --once --no-publish --batch 500
```

This reads 500 sites, writes the index to `state/out/` and stops. Without `--once` it keeps going and builds a new index every 24 hours (`--publish-hours`). `deploy/` holds the systemd units used on the server: the crawler runs all the time and the Common Crawl reader runs weekly. When the index changes, the server pushes it to the `data` branch with a tag, and `.github/workflows/release.yml` turns that tag into a release.

## License

Code: MIT. Index files: [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).

The `curlie-*.txt` seed lists hold hosts from Curlie, licensed under [CC BY 3.0](https://creativecommons.org/licenses/by/3.0/): With content from Curlie.org - the largest human-edited directory of the web. Contribute by submitting a website or becoming an editor.
