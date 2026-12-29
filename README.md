# chicago-data-analyst

An MCP server that lets Claude (or Cursor, or any MCP client) read Chicago's open data and City
Council roll calls, straight from the source. Ask about crime, permits, 311, grants or a vote in
plain English; it queries the City of Chicago Data Portal and the City Clerk live, and the data
comes back with a citation to repeat. Ask for a number by ward and you get a shaded map of the 50
wards. No account and no key. Installed on your computer, it sends nothing about you or your
questions anywhere but the two city sources. By URL, my server logs which tool ran, whether it
worked and how long it took, and nothing you asked.

Version 1.6.0. MIT licensed.

## Install

**a. Add it by URL (nothing to install).** It runs on a server, so there is nothing to set up on
your computer.

In Claude, go to Customize → Connectors → Add custom connector, give it a name, paste this URL,
choose "No sign-in" and add it:

```text
https://chicago.larryfgordon.com/mcp
```

Free plans allow one custom connector. On a Team plan, an owner adds it for the organization.

When you use the URL, your tool calls pass through a server I run. It logs the tool's name,
whether it worked, how long it took and when. A failure may add a line naming the kind of error,
the upstream's HTTP status, or where in the code it failed. It does not log what you asked. The
host keeps ordinary request records too: the time, and the address the request came from, which is
Claude's servers, not your computer. If you would rather not, install it and run it yourself.

The other options run it on your computer. You need Python 3.12 or newer. The quickest path uses
[`uv`](https://docs.astral.sh/uv/), which fetches the right Python for you if you don't have it.

**b. Claude Code.** One line:

```bash
claude mcp add chicago -- uvx --from git+https://github.com/gordlf11/chicago-data-analyst chicago-data-analyst mcp
```

**c. Claude Desktop or Cursor, by config.** Add this to Claude Desktop's config
(Settings → Developer → Edit Config) or to Cursor's `~/.cursor/mcp.json`, then restart the app:

```json
{
  "mcpServers": {
    "chicago": {
      "command": "uvx",
      "args": [
        "--from", "git+https://github.com/gordlf11/chicago-data-analyst",
        "chicago-data-analyst", "mcp"
      ]
    }
  }
}
```

If the app says it can't find `uvx`, put the full path there instead (run `which uvx` to get it).

**d. Without `uv`.** Clone and install with pip (a virtual environment is a good idea):

```bash
git clone https://github.com/gordlf11/chicago-data-analyst
cd chicago-data-analyst
pip install .
```

Then use `chicago-data-analyst mcp` as the command — for example
`claude mcp add chicago -- chicago-data-analyst mcp`, or `"command": "chicago-data-analyst", "args": ["mcp"]`
in the config above.

To install `uv`: `brew install uv` on a Mac, or `curl -LsSf https://astral.sh/uv/install.sh | sh`.

**e. One-click bundle (Claude Desktop).** When a release carries a `.mcpb` file, you can download
it from this repo's [Releases page](https://github.com/gordlf11/chicago-data-analyst/releases)
and double-click it; Claude Desktop installs it for you. Until one is posted, use (c).

## Try these

Copy one and paste it into Claude. Each is written in plain English and steers around the tool's
rough edges: the council search needs a word to look for, so "the most recent vote" is asked as
"ordinances acted on in the last 30 days"; the first 311 question on a quiet server can be slow;
and the grant tables are thin in any one year, so grant dollars are asked for since 2020.

**Three to start with**

1. **What did City Council just vote on?** Help me understand what City Council voted on at its
   most recent meeting. Search for ordinances acted on in the last 30 days, pick the items that
   matter most, and tell me what each one does and how the vote split. Is there a data point that
   shows what their core agenda is?
2. **Where is the economic momentum?** Give me a highlighted map of the wards with the most
   economic momentum. Judge it by building permits and reported construction cost over the last
   12 months, plus city grant dollars (Small Business Improvement Fund and Neighborhood
   Opportunity Fund) since 2020. Score each ward, paint the map, and tell me the top five and what
   is driving each one.
3. **A brief on my ward.** My ZIP code is 60622. Write me a short brief on my part of Chicago.
   Start with 311 requests, new business licenses and food inspections for my ZIP code over the
   last 12 months, compared with the year before. Then tell me which ward covers my ZIP code (ask
   me to confirm if it is split between wards) and add that ward's crime and building permit
   trends, and how my alderperson voted at the most recent City Council meeting.
   (Put your own ZIP code in place of 60622.)

**One for each kind of data**

4. **Crime.** Which five wards had the most reported crime per 1,000 residents over the last 12
   months, and which five had the least? Map it. Then show how the highest ward's monthly numbers
   have moved over the last three years.
5. **Building permits.** Compare building permits issued with reported construction cost across
   the city over the last five years. Which wards saw the most construction dollars in the last
   12 months, and is any ward's total mostly one big project?
6. **311.** How have 311 service requests moved across the city over the last 12 months, compared
   with the year before? Then map requests per 1,000 residents by ward and tell me which wards
   stand out. The 311 table is large, so the map may take a moment.
7. **Business licenses.** Where are new businesses opening? Map new business licenses per 1,000
   residents by ward for the last 12 months, name the top five wards, and show the citywide
   monthly trend against the year before.
8. **Grants.** Who received the largest Small Business Improvement Fund grants since 2020? List
   the top ten with their ward and amount. Then total the grant dollars by ward, map it, and tell
   me which wards got the most and the least.
9. **Council votes.** Search City Council legislation for "ChiBlockBuilder" since January. List
   what passed, then pull the roll call on the most recent one and tell me who voted no or was
   absent.
10. **Food inspections.** How many food inspections has the City done in ZIP code 60608 each
    month over the last two years? Is the last full month up or down from the same month a year
    earlier?
11. **Traffic crashes.** Show traffic crashes and total injuries across Chicago for the last five
    years. Compare the last full year with the one before it, and tell me how this year is
    tracking so far.

With a local install, follow any map with: "Open that map in my browser."

## The fifteen tools

| Tool | What it does |
|---|---|
| `list_categories` | Lists every category and subcategory, with how many watchlist datasets sit in each. |
| `list_datasets` | Lists the watchlist datasets in a category, optionally one subcategory. |
| `describe_dataset` | Describes one dataset: its metrics, geographies, related datasets, caveats and citation. |
| `search_dataset` | Searches the whole Chicago Data Portal by keyword, not just the watchlist. |
| `get_trend` | A time series for one dataset, citywide or for one area, with a period-over-period comparison. |
| `compare_datasets` | Compares two related datasets' trends over the same window. |
| `chart_figure` | Draws a chart (SVG plus its spec) of a dataset's trend. |
| `list_projects` | Lists the recipients of a grant or incentive program: who, which ward, when, how much, plus the count and dollar total. |
| `search_legislation` | Searches City Council legislation in the Clerk's record by keyword and date. |
| `get_roll_call` | Every recorded roll call on one matter: the tally and each member's vote, with ward. |
| `get_by_ward` | One value per ward (all 50) for a dataset with a ward column, over a date range, with its caveats. Totals, or per-capita (per 1,000 residents). |
| `ward_map` | Draws a map of the 50 wards (SVG plus its spec), shaded by a dataset's values by ward; locally it also saves the map as a page and can open it in your browser. Totals, or per-capita (per 1,000 residents). |
| `paint_ward_map` | Draws the 50-ward map from your own `{ward: value}` numbers — grant dollars by ward, a custom blend — the same SVG figure as `ward_map`. |
| `get_zip_wards` | Which wards a ZIP code falls in, by each ward's share of the ZIP's 311 requests over the last 12 months (shares of requests, not of area or residents). |
| `get_budget` | The City's annual budget as passed: dollars appropriated by year, department and fund type from 2011, with year-over-year change. The mayor's proposal for the coming year is kept apart and labelled. |

## The datasets

Fourteen datasets from the City of Chicago Data Portal.

**Public Safety**
- Crimes - 2001 to Present

**Transportation**
- Traffic Crashes

**Buildings**
- Building Permits

**Service Requests**
- 311 Service Requests

**Community & Economic Development**
- Business Licenses
- Grants & Incentives — seven Financial Incentive Projects tables:
  - Neighborhood Opportunity Fund (NOF) Small
  - Neighborhood Opportunity Fund (NOF) Large
  - Small Business Improvement Fund (SBIF)
  - TIF Works
  - (TIF-Funded) Economic Development
  - Property Tax Abatement - 2021-Current
  - Property Tax Abatement - 2011-2022

**Health & Human Services**
- Food Inspections

**Administration & Finance**
- Budget - Appropriations (the 2024 budget)

`search_dataset` reaches the rest of the portal, so you can find other datasets by name. The trend
and chart tools work on these fourteen; `list_projects` works on the seven grant and incentive
tables. `get_by_ward` and `ward_map` work on the ones with a ward column: Crimes, Building Permits,
311, Business Licenses and the seven grant and incentive tables.

## How it works

- **Live queries.** Each question goes to data.cityofchicago.org at the moment you ask. Results are
  cached for one hour in `~/.chicago-data-analyst` (set `CHI_CACHE_DIR` to move it). Old cache files
  are swept after seven days.
- **Council tools** read the City Clerk's eLMS (api.chicityclerkelms.chicago.gov) live.
- **Two hosts, nothing else.** Every request this tool makes goes to data.cityofchicago.org or
  api.chicityclerkelms.chicago.gov. Portal search uses the portal's own catalog, too.
- **Citations.** `describe_dataset`, `get_trend`, `compare_datasets` (for each side),
  `list_projects` and `get_by_ward` return a citation naming the dataset and its id.
  `get_roll_call` cites the Clerk's record number; `search_legislation` cites the Clerk's eLMS.
  `chart_figure`'s spec names the dataset it drew; `ward_map` prints the citation in its caption
  and its spec. The listing tools and `search_dataset` don't return one. Repeat the citation when
  you use the number.
- **Caveats.** Most datasets carry notes on where they fall short: what they count, what they leave
  out, which geographies they have. `describe_dataset`, `list_projects` and `get_by_ward` return
  them; read them before you quote a trend. Crimes, Building Permits and Business Licenses have none.
- **Partial periods.** `get_trend` returns `current_partial` and `last_complete`. The current month
  is usually not over yet, so comparing it with a full month a year ago makes things look like they
  dropped. When `current_partial` is true, quote `last_complete`. The portal also publishes late:
  crime records trail by about a week. `data_through` is the date of the table's newest record,
  and a month the records don't yet reach the end of is not counted as complete.
- **Ward maps.** `ward_map` shades each ward by one of up to five quantile bins (a light-to-dark
  blue scale); a ward with no records is hatched, and the legend shows each bin's range. The ward
  shapes are the 2023 ward map, packaged with the tool, so drawing one needs no extra request. A
  range's end date is not included. Records before May 2023 carry the previous ward map, so a range
  that starts earlier comes with a warning.
- **Seeing the map.** The map comes back as an SVG of about 14 KB, small enough for Claude to show as
  an artifact in the chat. In the local install it is also saved as a page under
  `~/.chicago-data-analyst/maps/`, and you can ask Claude to open it in your browser. Saved maps are
  cleared out with the rest of the cache after a week. By URL, the map comes back in the chat only:
  nothing is saved and no browser opens.
- **A link to the map.** By URL, `get_by_ward` and `ward_map` also return `view_url` for crime,
  building permits, construction cost, 311 requests and business licenses: a link to the same
  values as an interactive map on [larryfgordon.com/chicago](https://larryfgordon.com/chicago), for
  ranges from May 2023 on. The tool sends nothing to that site. Opening the link is an ordinary
  visit to it, and the link is tagged (`utm_source=chicago-mcp`) so the site can tell the visit came
  from this tool. A local install returns no link unless you set `CHI_VIEW_LINK_BASE` to a page of
  your own that reads `metric`, `from`, `to` (included) and `scale` from its address.
- **Per-capita.** `get_by_ward` and `ward_map` take `scale: "per_capita"` to divide each ward's
  value by its population and report it per 1,000 residents, so a small ward and a large one compare
  fairly. Population is the ACS 5-Year table by ward, packaged with the tool and cited in the result;
  a ward with no known population is returned as no data.
- **Paint your own numbers.** `paint_ward_map` draws the same 50-ward figure from a `{ward: value}`
  map you supply. To **map funding**, call `list_projects` for a grant or incentive table, sum the
  amounts by ward, then pass that map to `paint_ward_map` with a title and caption. Any blend you can
  compute by ward, it can draw.
- **The first roll call is slow.** On a fresh install, the first `get_roll_call` takes about 15
  seconds: it looks up the ward for each of the ~50 members. Those lookups are cached for 30 days,
  so later roll calls are much faster (the matter itself is still fetched live).
- **Searching legislation.** The Clerk's search matches any word and lists the newest first. So pass
  a date — `on`, or `since`/`until` — whenever you know one. Searching "Morton Salt" with
  `on=2022-03-23` returns O2022-883, which passed 48 Yea, 2 Absent.

## What it touches on your computer

By URL, nothing. It runs on the server, not on your computer. The rest of this section is about
the local installs.

Claude Desktop warns that any extension you install "will grant this extension access to everything
on your computer." It shows that for every local extension. A local MCP server is a program that runs
as you, and the bundle format has no way to ask for less. So judge this one by what it does, which
is all in `src/` and short enough to read:

- **Reads** only its own files: the two dataset lists and the ward shapes that ship inside it.
- **Writes** only its cache folder, `~/.chicago-data-analyst` (or `CHI_CACHE_DIR`), including the
  maps it saves in `maps/`. Delete it any time.
- **Connects** only to data.cityofchicago.org and api.chicityclerkelms.chicago.gov.
- **Runs** no other program, except, when you ask it to open a map, a short-lived helper (its own
  Python) that starts your default browser. It sends nothing about you or your questions anywhere else.

If you would rather not take that on trust, run it from a clone and read it first.

## What is not here

The reviewed council scorecard. That's editorial work — I read the votes, decide what they mean and
publish that at [larryfgordon.com/chicago/council](https://larryfgordon.com/chicago/council).

This tool gives you the raw record so you can make your own read. `get_roll_call` returns the
Clerk's record as published. It doesn't say what a vote meant or whose side it was on.

## Limits

- Trends and charts cover the fourteen datasets above, not the whole portal. Project lists cover
  the seven grant and incentive tables.
- Per-capita uses a packaged ACS 5-Year ward population table of a fixed vintage, reported uniformly
  per 1,000 residents; it is not a live Census figure and is not a dollars-per-resident rate.
- Not every dataset has every geography. Food Inspections is by ZIP code only. Traffic Crashes is by
  police beat only. The grant tables are by ward only.
- Some tables are stale. The portal last updated NOF Large and (TIF-Funded) Economic Development in
  2023. The grant tables list a project only after its final payment.
- The budget is the 2024 appropriations only.
- `list_projects` doesn't return an ordinance number. To get from a grant to its vote, search the
  legislation by name with the approval date.
- There's no "everything Ward N voted on" call. Search for the matter, then pull its roll call.
- Ward lookups on a roll call get 40 seconds. If some wards come back empty, ask again and they fill
  in.
- Data can arrive late or be revised. A number you read today can change tomorrow.
- Without a token, the portal may throttle heavy use. See the next section.

## Optional: a Socrata app token

You don't need one. If you hit rate limits, create a token in your account's developer settings on
data.cityofchicago.org. It gives you a key id and a key secret. Pass them as environment variables:

```bash
claude mcp add chicago -e SOCRATA_KEY_ID=your-key-id -e SOCRATA_KEY_SECRET=your-key-secret \
  -- uvx --from git+https://github.com/gordlf11/chicago-data-analyst chicago-data-analyst mcp
```

In a JSON config, add `"env": {"SOCRATA_KEY_ID": "...", "SOCRATA_KEY_SECRET": "..."}` next to
`"args"`.

## Run your own

The same server also runs over HTTP, so you can host it yourself. After installing it as in (d):

```bash
chicago-data-analyst serve --allow-cidrs 203.0.113.0/24
```

The allow-list takes address ranges in CIDR form, separated by commas (or set `CHI_ALLOW_CIDRS`).
A request from any other address is refused, except `GET /health`, which answers
`{"ok": true, "version": "1.6.0"}`. Point Claude at `/mcp` on your host. On a private network you
trust, use `--open` instead to admit anyone. It won't start without one or the other.

Run it behind a proxy or load balancer that adds the caller's address in X-Forwarded-For; the
allow-list trusts the last entry, so on a bare public port a caller could forge it. Claude also
needs an https address, so put TLS in front.

Check which address your host reports for Claude before you rely on Anthropic's published ranges.
On Google Cloud Run, calls from Claude reached our deployment with `0.0.0.0` as that last entry,
so the list there needs `0.0.0.0/32`.

It listens on port 8080, or `$PORT`, or `--port N`. In this mode it saves no map pages and opens no
browser. Each tool call leaves one log line on stdout with the tool's name, a status and a
duration. A failure may add a line naming the kind of error. Never what you passed it.

## License

MIT — see [LICENSE](LICENSE). The data belongs to the City of Chicago; see [NOTICE.md](NOTICE.md)
for sources and terms. This project is not affiliated with or endorsed by the City. The data is
evidence, not advice.
