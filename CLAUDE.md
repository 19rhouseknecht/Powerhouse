# Powerhouse — working notes for Claude

Flask app (single `app.py`, templates in `templates/`, CSS in `static/css/style.css`, release machinery in `releases.py`)
hosted on PythonAnywhere. SQLite at `instance/app.db`; tables are created and columns added at boot (`add_column_if_missing`
near the end of `app.py`). Schema changes must be **additive only** (new tables / nullable or defaulted columns) so a
rollback to an older build keeps working. **Never delete anything** — data, files, branches or features — unless the user asks.

## Nothing goes out by itself (the user, Dec 10, 2026: "dont ever do anything automatically like email customer or write to jobber. always require approval for now")
No email, text, letter, Jobber change, QuickBooks change or any other message to a client or outside system leaves unless a person presses
the button for that one thing. Making an invoice due, a client approving, a job being completed, a past-due date passing: these only
make something READY and tell the office (1.68.1: `make_invoices`, `invoices_on_completion`, `save_job_terms` email nothing; the office
presses Send it / Email the approval link, `send_approval_link`). Reading from Jobber/QuickBooks is fine.

## How a change ships (do all of it yourself; never ask "should I merge?")
There is no test site: `main` is live. A change reaches `main` only through a pull request whose **tests** check passed.
The user said (Nov 11, 2026): "there is tests you can run that if they pass it merges" — so once the check is green, merge it.
1. **Branch** from the newest main: `git fetch origin main && git checkout -b <what-it-is> origin/main`.
2. **Build it, with tests.** Add or extend a `tests/test_*.py` for what changed (see `tests/harness.py`: `make_site()`,
   `sign_in()`, `check()`, `done()`). A page that changes what it does in the browser gets browser checks
   (`tests/test_pipeline.py` is the pattern; it skips where no browser is installed).
3. **Bump `VERSION`**: minor (1.4.0) for something new, patch (1.3.1) for a fix. `python tools/check_version.py origin/main`.
4. **Run the tests locally**: `python run_tests.py` must end `0 failed`. In a Claude Code cloud session, point the browser
   test at the preinstalled Chromium: `PW_CHROMIUM=$(ls -d /opt/pw-browsers/chromium-*/chrome-linux*/chrome | head -1) python run_tests.py`.
5. **Commit and push the branch.** The commit/PR title is the build's title on the Releases page; the body is its notes:
   plain words for the user, what changed and why.
6. **Open the pull request** with the REST API (`gh pr create` uses GraphQL, which these sessions refuse):
   `gh api repos/19rhouseknecht/Powerhouse/pulls -f title="1.4.0 — …" -f head=<branch> -f base=main -F body=@notes.md`
7. **Wait for "tests"** (a few minutes):
   `gh api repos/19rhouseknecht/Powerhouse/commits/<head-sha>/check-runs --jq '.check_runs[] | {name, status, conclusion}'`.
   Red: read the log (`gh api repos/19rhouseknecht/Powerhouse/actions/runs?branch=<branch>`), fix, push again.
8. **Merge it yourself** when green and up to date with main (`gh api repos/19rhouseknecht/Powerhouse/compare/main...<branch> --jq .behind_by` = 0;
   otherwise rebase on main, settle any overlap keeping both sides' work, push, wait for tests again):
   `gh api -X PUT repos/19rhouseknecht/Powerhouse/pulls/<n>/merge -f merge_method=squash -f sha=<head-sha> -f commit_title="1.4.0 — … (#<n>)"`.
   Leave the branch. Then tell the user it is merged and will go live by itself.
9. Never push straight to `main`, never force-push `main`, never merge a red or still-running check.

## What the live site does with main (`releases.py`, Settings → Releases, `RELEASES.md`)
Auto-deploy takes the newest `main` only when its own "tests" run passed, or the pull request it came from passed
(`releases.passed`). Every deploy compiles every `.py` first, backs up the database, never touches `instance/`,
`static/uploads/` or the virtualenv, and reloads the web app. Admins can still deploy or roll back to any build by hand.
Keep the workflow and job name `tests` (`releases.CHECK_NAME`).

## Jobber (`jobber.py`, Settings → Jobber)
Read only, with ONE exception: `jobber.client_edit` (1.72.0), called only by Send to Jobber (`jobber_send_client`) when a person ticked the box for that one client; never call any other Jobber mutation, and never from a timer. GraphQL queries are built from `jobber.WANT` and trimmed to the fields Jobber's
schema reports (introspection), so add a wanted field there, not in a hand-written query. Every record keeps Jobber's id
(`jobber_id`, `jobber_quote_id`, `jobber_request_id`), which is how pulling again never duplicates; a record edited here after
the last pull (`updated_at > jobber_synced_at`) only gets blanks filled. Tests replace `jobber.TRANSPORT` and `jobber.SLEEP`.
`tests/test_upgrade.py` boots the code on main, then this build on the same database: keep schema changes additive.

## Cooper listener (`tools/cooper_price_listener.py`)
Runs on the office computer, not the server; downloaded from Settings → Local Cooper Updater. Bump `LISTENER_VERSION` when it
changes (the site shows when the office runs an older one). It never applies a price: results go through the review page;
product pictures are saved at once but never over one uploaded by hand. `tests/test_cooper_listener.py` drives it against a
pretend Cooper site (`COOPER_HOME`, `COOPER_BROWSER_CHANNEL`, `COOPER_BROWSER_PATH`).

## Never commit
`instance/`, databases, uploads, keys or tokens (`.gitignore` covers the usual ones; look anyway).

## Looks: Modern (default) and Dark (`base.html`, `static/css/`, `tools/build_modern_css.py`)
Each person picks Modern or Dark from the menu on their name (`User.theme`: '' = Modern, 'dark'; `set_theme`). Dark is
`style.css` alone, exactly the classic look. Modern = `style.css` + `modern-colors.css` (GENERATED: every color in style.css
mapped to the light violet palette) + `modern.css` (hand-written: fonts, shapes, the sidebar, the navy hero), every rule
scoped to `html[data-theme="modern"]`. **After any change to style.css run `python tools/build_modern_css.py`**
(`tests/test_theme.py` fails while it is stale), then check the page in both looks; fix a Modern-only problem in modern.css.

## Caden, the quote builder (`build_ai_quote_response`, 1.54.0: one call, about 30 seconds)
The user's rules (Dec 3, 2026): Caden uses premade Services in the options; anything else he lists as parts (name, quantity,
unit); the office picks every part's Pricing Sheet item itself (Needs a price: likely matches, search, Type it in). So: ONE AI call
(`powerhouse_quote_plan`, `STEP_TIMEOUTS` 60 s, effort low, `max_retries=0`, a timeout goes straight to OPENAI_MODEL); the prompt
carries the job, site visit, generator work and the Services library, NEVER the Pricing Sheet; any item/price Caden returns is
dropped; parts are never matched automatically (no `price_missing_from_sheet` on a build); quoting never touches Unconfirmed
items by itself (`sheet_matches`; `find_pricing_items` only with `cooper=1`, the person's own search on the quote, see 1.59.0). No parts-list step, no Caleb review, no wording pass (the old helpers remain,
unused). Lighting: the app lays out the lights (`apply_lighting_plan`, `lighting_wiring`, wire and connectors). A build reports its
stage for the live view (`caden_stage`, `Quote.ai_stage`, `caden_status`), beats (`caden_beat`), and only the newest build writes
(`Quote.ai_run`, `check_caden_run`). Test fakes answer by `text.format.name` and read `REQUIRED_TIERS_IN_ORDER` from the prompt.

## The quote page (1.55.0, the user's rules of Dec 3, 2026)
A draft's options are always in edit mode (no "Edit this option manually"; `edit_quote_option`, Save this option comes back to
`#option-<id>`). Every option lists `WARRANTY_LINE` ("Lifetime craftsmanship warranty") for the client; it is never a cost or a
stored line. The presentation shows NO pictures of materials. Labor: no Accept; Mike's time goes straight onto the quote's lines
(`apply_labor_suggestions`, shown in place from `suggest_quote_labor`'s `filled`, `QuoteOptionService.mike_labor`) and onto the
Pricing Sheet item while it has none, so that part is never asked about again. **1.58.2 (the user, Dec 7, 2026: "everything being
done is by human it should just do it not run it through ai")**: nothing the office does by hand runs the AI. Mike is asked only
by the Ask Mike for times button (`data-labor-ask`), never on page load, at most `MIKE_LABOR_TIMEOUT` s, no retries. "Type it in"
takes a labor time (`typed_labor_<i>`); a labor time typed there or changed on an option's line is kept on the Pricing Sheet item
for good. **1.58.3**: "Type it in" also takes where to get it (`typed_link_<i>`, optional): a link becomes the item's `product_url` and the line's source (`set_line_source`), a few words go to the item's notes and the line's `source_note`. Every OpenAI client is `_limited_openai` (`AI_DEFAULT_TIMEOUT`, no retries unless a call says otherwise).

## Archived jobs (1.56.0)
A job is archived with a reason (`archive_job`, `JOB_ARCHIVE_REASONS` + optional words; `Job.archived_at`, `archive_reason`,
`archived_by_user_id`), never deleted and its `status` never changed; `Job.bucket` is 'archived' first. Every open-jobs list
filters `Job.archived_at.is_(None)` beside the completed/declined filter: keep both together in any new one. Bring it back
(`unarchive_job`) clears it and keeps the reason in the job's notes.

## Payment terms, invoices, the client's link (1.57.0, the user's rules of Dec 3, 2026)
On a job's accepted option the office saves terms (`billing.TERMS`: 50/50 · 33/33/33 with a typed milestone · 6 months
interest-free financing · paid in full on completion), how the client approved (verbal: approved now, never asked again;
consent: the link asks) and extra line items/notes for the client: one `JobAgreement` per job, its `JobInvoice`s (pending ·
due · paid · void; never deleted). Amounts are `billing.schedule` only (cents exact, the last takes the remainder) on the
option's `client_total` plus the extras. Invoices are made on approval (`make_invoices`: approval ones due and emailed), the
milestone one by the office's Send it now, completion ones when the job becomes completed (`invoices_on_completion`). Changing
terms voids unpaid invoices; once anything is paid they no longer change. What a client owes is `Job.balance_due` /
`balance_left`, `Client.balance_due`. The client's page is `/c/<token>` (signed out, never the office's lines or labor): approve,
then Pay by credit card (Stripe Checkout; paid only when Stripe says so: `client_card_done` asks Stripe, the webhook is
signature-checked) or Pay by check. Email leaves only through `send_client_email` → Gmail (Settings → Invoices & payments;
send-only scope, tokens encrypted with `supplier_cipher`); it never raises: without Gmail the office is told to copy the link.
Google and Stripe are called only from `billing.py` (tests replace `billing.TRANSPORT`).
Residential / Commercial: `Quote.kind`; Commercial is 1 option and Caden gets `COMMERCIAL_RULES` (plain scope, no fluff).

## Commercial quotes (1.58.0, the user's rules of Dec 4, 2026)
The commercial side of Generate Quote works the way the office bids (the Onsemi bid): upload the bid documents (`QuoteDocument`,
PDF/.docx/text, kept under `instance/bid-docs`, served only by `bid_document_file`; Remove only hides one), ONE AI call
(`review_bid_documents`, `powerhouse_bid_review`) says what to look out for (missing · risk · clarify · exclude · terms) and the
line items (never a price), kept as `Quote.bid_review_json`; the office ticks lines in (`use_bid_review`) and Cooper prices
what clearly matches (`cooper_price_lines`, strong unique Pricing Sheet matches only); the rest is manual: on a commercial quote a
typed price prices the line. Every line keeps where its price came from (`source_url`, `source_note`, `source_price`,
`source_at`): a Pricing Sheet item's Cooper page and part number are recorded for every line in one place (the `before_flush`
hook `_quote_lines_before_flush`), a typed link or note through "Price from" (`set_line_source`). Labor on a commercial draft is
the Commercial & Industrial rate sheet (Settings, `commercial_rates()`: standard $125, Saturday/emergency $187.50, Sunday/holiday
$250 per hour per tech; `Quote.rate_key`, `Quote.labor_rate`), set on every line by the same hook; travel is the sheet's flat
fee per dispatch by miles (`commercial_travel_fee`; past the last band a custom quote). A commercial build carries the bid
documents and the watch-outs to Caden.
**Golden rules** (`GOLDEN_RULES`, in Caden's residential prompt and enforced by `apply_golden_rules`): a service upgrade's top
option always includes a whole-home automatic transfer switch (added as a part to price when Caden leaves it out). Add a new
golden rule there, with its own enforcement. **Generator maintenance plans** (Bronze $971.16, Silver $1,610.09, Gold $2,409.89,
Platinum $3,397.09 a year) are Services in "Generator maintenance", added once (`maintenance_plans_once`, never re-added).

## The job form and server errors (1.58.1, the user's report of Dec 4, 2026)
Making a job was slow and ended in a 500: the form loaded EVERY client (and, through `Client.jobs` selectin, all their jobs,
visits and Jobber records) on every open and every Create job. The job form names ONE client (`render_job_form`: the one
posted, the job's, or `?client_id=`); everyone else is found by typing (`client_lookup`, `/clients/lookup`, 12 at most, no
jobs loaded; `static/js/job_form.js`). Never pass the whole client list to a page again. The street address suggests addresses as
it is typed from Photon (photon.komoot.io, OpenStreetMap, called from the browser, nearer Power House first, US only; a pick fills
street, city, state, ZIP; typing by hand still works). A page that fails (500) writes what broke to
`instance/server-errors.jsonl` (`record_server_error`, a file because the error may be the database; the last
`SERVER_ERRORS_KEEP`), shows admins the error's words, and lists them on Settings → Bug Reports → Server errors.
**Never hold the database while waiting** (1.58.1): SQLite has one write lock; a session that has flushed holds it until commit, and
every other page that saves waits up to 30 s and then fails (500). Caden's heartbeat/stage (`side_write`) skip while their own
session holds it (`session_is_writing`) and wait at most `SIDE_WRITE_WAIT_MS`. Commit before any AI call, network call or long
loop. `tests/test_every_page.py` opens every GET address (admin and crew, real ids and missing ones) and fails on any 500:
keep it passing; a new page is covered by itself.
**A quote opens at once (1.58.4, the user, Dec 7, 2026: "it should just be pulling from the database, it should be instant")**: the
quote page never waits on the Pricing Sheet search. `build_missing_quote_groups(quote, seconds=MATCHES_PAGE_SECONDS)` looks for
likely matches (`sheet_matches`) for at most that long; the rest are `matches_pending` and the open page asks for them
(`quote_likely_matches`, `MATCHES_ASK_SECONDS` a time, then reloads unless something was typed). What is found is kept on the
quote (`Quote.sheet_matches_json`, `kept_sheet_matches`, `MATCHES_KEEP_HOURS`), written with one UPDATE after the search, only by
the page and its asks. The full Services list is on the page once (`#all-services-options`), never per unpriced item; name
comparisons go through `similar()` (cheap bounds first). Never put a Pricing Sheet search, network call or AI call back on a
page load. `tests/test_quote_opens_fast.py`.

## Finding a part from the quote page (1.59.0, the user, Dec 7, 2026: "how can i avoid this process and just stay in the power house flow quote page the whole time?")
The quote's Find it box (`find_pricing_items?cooper=1`) reads what was typed through `search_terms`: a size (16x16x8, 16 x 16 x 8,
16 by 16 by 8) is one term matched by `size_pattern` (16 in. x 16 in. x 8 in., 16.00 X 16.00 X 8.00; never 16x16x6 or 160x16x8),
words also match their plural's stem (`word_stem`), a part number matches with or without dashes, and `specs_json` is searched too.
It shows Cooper's catalog items on the Pricing Sheet (Unconfirmed, "not confirmed yet", ranked after confirmed ones); Use this
confirms one (`confirm_sheet_item`). Every other search (a job's materials, services) is unchanged. **Search Cooper** queues a
`PriceSyncRun` mode 'search' (`start_cooper_search`, `search_json`), handed to the office listener before anything else waiting
(listener v2.11+, `COOPER_SEARCH_VERSION`; older ones fail with "download v2.11"); the listener runs Cooper's own search signed in
(`search_cooper`, `READ_SEARCH`), posts the products (`local_cooper_search`: an existing item by its part number is used as it is,
never re-priced or doubled; a new one is added Unconfirmed through `add_catalog_product`, with Cooper's page as `product_url`), then
their pictures, then finished. The page polls `cooper_search_status` and offers Use this on each. A search nobody picks up fails
after 10 minutes so it never holds the queue. Needs a price: each item has a red Remove · not needed button (`remove=<i>` to
`use_quote_prices`; `skip_<i>` still works). `tests/test_quote_cooper_search.py`.

## A price from the internet (1.60.0, the user, Dec 7, 2026: "can the ai just get a price from the internet of a part matching whats typed in? ... we can save that item", "show a little image of what it found and a link to where its from")
Needs a price → **Find a price online** (each item; "for all" runs them one at a time from the browser): ONE AI call with web search
(`find_price_online`, `WEB_PRICE_SCHEMA`, `WEB_PRICE_TIMEOUT`, no retries), only when pressed, after a commit. The page it names is
opened by the site (`fetch_public`: public https only, `WEB_CHECK_TIMEOUT`, `WEB_TRANSPORT` in tests): `seen` True (the price is
on it) · False · None (the store won't show it to a program); a missing picture is read from the page (`page_picture`). The find
is kept on the quote (`Quote.web_prices_json`) and drawn with its picture and a link to the store. Nothing is priced until **Use
this price**, which fills and submits Type it in (`typed_image_<i>`: the picture is fetched after the commit and kept as
`image_source` 'web'). `tests/test_quote_web_price.py`.

## A mark-up on a line, information lines on a Service (1.61.0, the user, Dec 7, 2026: "a mark up percentage which would only apply to the part cost * quantity. it would not mark up the labor time", "informational line items. so things that dont really have any cost")
Each quote line has `QuoteOptionService.markup_pct` (the option editor's `line_markup[]` / `new_line_markup`, `clean_markup`: blank 0, never
negative or over `MARKUP_MAX`). It marks up only the parts: `part_cost` (quantity × the part's unit price) + `markup_amount` = `material_total`;
`labor_total` is never marked up; `total` = `material_total` + `labor_total`, so the option, the client total and the agreement follow. `unit_price`
stays the unmarked figure. A Service's information lines are `Service.info_json` (the Service form's `info_line[]`, saved only when the form
carries `info_sent`; `INFO_LINES_MAX`): no cost, ever. A quote shows them through `QuoteOption.info_rows` / `info_lines` (each once, never one the
bullets already say) on the draft and as `<li class="info-line">` for the client (presentation, client page) before the warranty. Duplicating
a Service copies them. `tests/test_quote_markup_info.py`.

## Take a call (1.62.0, the user, Dec 9, 2026: "a sidebar page for our crm who takes calls all day ... it all has to be on one page that isnt scrollable")
Sidebar → Clients & Jobs → **Take a call** (`take_call`, `/calls`; needs view_clients and view_jobs). ONE screen, no scrolling at a laptop's
size (`.app-page:has(.call-desk)`; below 900 px wide or 560 px tall it stacks and scrolls): who's calling (type a name, phone or street:
`client_lookup`; a pick fills phone, email and their address; typing past a pick is a new client), where (Photon suggestions through
`window.PHPick` from `job_form.js`; a pick gives the point, an address typed by hand is looked up whole), what about (an optional title,
else the description's first line). The map is a Google Maps embed of the address; how far is `call_distance` (POST, the point →
`drive_from_shop`, the same estimate as `calculate_estimated_drive_time`; the shop's place is looked up once and kept in the setting
`dispatch_coords`, `dispatch_coords()`, committed before the lookup). Save makes the client (lead source "Phone call") when new — a
picked client only gets blanks filled — and a job under them (status new_request, the next job number, who took it in its notes,
the drive when known), then comes back clear with a link to the job. Opening the page calls no map service. `tests/test_take_call.py`.

## Scheduling and the time clock, simple (1.63.0, the user, Dec 9, 2026: "from the schedule page you should be able to click on a day on the calander and select a job to assign it ... the job you select for cloking in to a visit should only be your jobs assigned to you for the day")
**The schedule** draws only the days on screen (`schedule_events(first, last, user)`: visits in that window, reviews, quote presentations,
a job's run of work days, never a job whose visits came from Jobber; never `Job.query.all()` again). Whoever may see every schedule
(`view_all_schedules`, `can_schedule()`) gets a ＋ on each day (or clicks an empty spot): Schedule a job (`static/js/schedule.js`) lists jobs
waiting to be scheduled and searches open jobs (`schedule_jobs`, 12 at most), then what (`SCHEDULE_WHAT`), start/end, working days in a row
(weekends skipped unless it starts on one, `SCHEDULE_MAX_DAYS`) and who's going → `schedule_assign`: one `JobScheduleVisit` a day with
`jobber_id` '' (times stored UTC via `local_to_utc`, Pennsylvania's clock), the job assigned to the first person when nobody is, an
approved job → Work scheduled. ✕ takes a visit made here off (`remove_schedule_visit`); Jobber's own visits stay. **The time clock**
lists only the person's jobs today (`scheduled_today(user)`: their visits, their assigned work days, reviews and presentations, open jobs
only; `pa_today()`), each with Start visit / Stop visit; `start_job_visit` refuses any other job. `todays_jobs` (Upload expense) reads the
same list. Stored UTC times are drawn through the `local` filter (time clock, timesheet). `tests/test_schedule_assign.py`.

## An option's price follows its lines (1.63.1, the user, Dec 9, 2026: "when i reopen a quote in the auto quoter and change some labor hour info the final number for that option doesnt change")
The saved quote's editor (`edit_saved_quote`) used to store every option's price box as a typed price, even unchanged, which froze
`QuoteOption.total` for good. A typed price goes only through `set_typed_price`: none when it equals the lines (`lines_total`), else
`manual_total_override` plus `manual_total_base` (the lines' total then). `price_typed` holds only while the lines still add up to the base:
change a line and the lines lead again. The draft shows the typed price with **Use the lines' total** (`use_lines_price`).
`typed_price_base_once()` (boot, once) cleared old typed prices on drafts and kept sent quotes' exactly. `tests/test_typed_price.py`.

## Options by hand on a saved quote; Platinum tops only 6+ (1.64.0, the user, Dec 9, 2026: "in manual edit of a quote, be able to add an option or duplicate an option to add line items in to. also be able to change the actual name like platiunum and economy", "on a quote less than 6 options platinum should never be the top option")
The manual quote editor (`edit_saved_quote`) names every option (`option_tier_<id>`, 30 characters, no two alike) and its submit buttons
`then=duplicate-<id>` / `then=add` save the page first, then `duplicate_quote_option` (a copy right above it, "<tier> 2", with its line items,
priced lines, their parts and a typed price; `_copy_row`) or `add_blank_option` (empty, at the top); `_place_option` renumbers positions and
sets `option_count`; at most `MAX_OPTIONS`. Tier names are no longer reset at every start: `tier_names_once()` (Setting
`tiers_no_platinum_top_once`) renamed only drafts of 2 to 5 options still on `OLD_TIERS_FOR`; sent quotes keep what the client saw.
`TIERS_FOR` 2 to 5 top out at Gold (3 = Economy, Silver, Gold). The presentation's footer: "Thank you for the opportunity to partner with you."
`tests/test_quote_options_edit.py`.

## The job board opens at once; a quote prints its prices (1.64.1, the user, Dec 9, 2026: "switching tabs to quoted jobs takes forever to load ... this should just be listing out a database table", "the print button when presenting a quote doesnt show prices on the paper")
`/jobs` counts the tabs in the database (`job_bucket_sql()`: Job.bucket's rules as one SQL CASE, kept identical; `tests/test_jobs_board_fast.py`
compares them) and loads only the open tab's jobs, never their quotes, visits, expenses, Jobber records or the client's other jobs (each
job carries `board_bucket`). Never load every job to count or filter the board again. Printing: a print rule must never hide every
`header` (the presentation's option name and price sit in `.proposal-option header`); the flow page's rule spares `.client-presentation`.

## Residential and commercial Services (1.65.0, the user, Dec 10, 2026: "for a service, be able to toggle from commercial and residential at the top ... or both ... if doing a residential quote only can pull residential services and commercial commercial")
`Service.markets` ('residential' · 'commercial' · 'both', default both, so older Services stay on every quote) is set by the two toggles at
the top of the Service form (`market_residential` / `market_commercial`, saved only when the form carries `markets_sent`; neither is refused)
and copied by Duplicate. Everything a quote pulls Services from goes through `services_for(quote)` (that market's and both, by `Quote.kind`):
Caden's library, Needs a price, the pricing repair, the quote page's searches (`find_pricing_items?market=`), and saving Caden's picks;
adding a Service by hand checks `service_fits`. The Service library filters by market (its tabs; 1.74.0: no market bubble on each card, the user: "it is known by what tab youre in"). `tests/test_service_markets.py`.

## A commercial proposal and its Exclusions (1.66.0, the user, Dec 10, 2026: "In generate commercial quote there needs to be an ability for writing a proposal with the ai based on the job, a section for exclusions")
A commercial draft has a Proposal panel (`_quote_commercial.html`, `#proposal`): **Write it with Caden** (`write_quote_proposal`, ONE AI call
only when pressed, after a commit: `write_proposal`, `PROPOSAL_SCHEMA`, from `proposal_facts`: the job, company, site visit, bid review and the
lines' quantities and names, never a price; without the AI `proposal_by_rules` + the bid review's 'exclude' items + `STANDARD_EXCLUSIONS`) fills
the boxes, nothing saved; **Save proposal** (`save_quote_proposal`, no AI) keeps the proposal as `Quote.introduction` and the exclusions as
`Quote.exclusions_json` (`save_exclusions`, one per line, `EXCLUSIONS_MAX`) and sets `Quote.proposal_saved_at`, after which a Caden rebuild never
rewrites the introduction. The presentation draws the proposal paragraph by paragraph and an Exclusions box; the client's page lists them
("Not included"); the manual editor edits both (`quote_exclusions`, any quote). `tests/test_commercial_proposal.py`.
**1.67.0 (the user, Dec 10, 2026: "Obviously add a scope of work section for a description of that as well")**: the proposal also has a
**Scope of work** (`Quote.scope_of_work`, text: a description, a line starting "- " is a point, drawn through the `scope_blocks` filter), written
by the same call (`PROPOSAL_SCHEMA` `scope`; without the AI the option's description and bullets, else its lines), saved by Save proposal
(`scope_of_work`) and the manual editor (`quote_scope_of_work`), and shown on the presentation between the proposal and the options, and on the
client's page.

## The Pipeline (1.68.0, the user's notes after the meeting with the head of Power House, Dec 10, 2026: "power house flow - pipeline new name. Remove the initial flow chart ... Just show the pipeline from new request to quote approved", "Dragging things around pipeline board would actually update the job itself")
Sidebar → **Pipeline** (`pipeline_page`, `/pipeline`; needs view_jobs; `/flow` redirects here). The old flow chart is gone from the site
(its `FlowChart` table and saved data stay). Six columns, `PIPELINE_STAGES` (each a `Job.status`): New request · Assessment scheduled
(`review_at`) · Assessment done — needs a quote · Quote ready — return day set (`quote_presentation_at`) · Presented — waiting on client ·
Quote approved (30 days after its last change). Archived jobs stay off. One query (`pipeline_data`, the client by a join, nothing else loaded).
Dropping a card (dragging is the only way since 1.74.0: the user, Dec 11, 2026, "get rid of the move to drop down") posts `pipeline_move` (JSON, CSRF header): the job's status becomes the column's, and a column with a day asks
for it first (`static/js/pipeline.js`, skippable); a job past the pipeline (scheduled, active, done, declined, archived) is refused. The days are
kept as typed (Pennsylvania's clock), like the job form. **The time clock**: Stop visit on a job still at New request / Assessment scheduled
moves it to Assessment done and asks "When are you going back with the quote?" (`quote_return_day`, `return_day_job`). Confirming a quote
lands on Quote ready when the return day is still ahead, else Presented. `tests/test_pipeline.py`.

## Where the materials are (1.69.0, the user's notes, Dec 10, 2026: "Be able to see where everything was ordered from to see if things are delivered and their estimated delivery date. Cant schedule until all materials arrive")
Each `JobMaterialOrderItem` keeps `supplier` (where), `order_ref`, `ordered_at`, `eta`, `tracking` and `arrived_at`, saved from the material
order's **Ordered & delivered** panel (`_material_deliveries.html`, `save_material_deliveries`: per row, or "Mark the rest ordered" /
"Everything arrived"). A job's state is `materials_counts(job_ids)` (one query) → `materials_words` (`job_materials(job)`): no order or no items
= ready. Sidebar → **Materials** (`materials_waiting`, `/materials`): every open job with materials still out, late ones first. The schedule
refuses **Work** on a job until everything is here unless "Schedule anyway" (`materials_override`) is ticked (`schedule_assign`; the box shows
it from `schedule_jobs`' `materials_ready`); other visits (site review …) are never held. The Pipeline's approved cards and the job page say
where the materials are. Nothing here talks to a supplier. `tests/test_materials_tracking.py`.

## Getting paid, and asking for a review (1.70.0, the user's notes, Dec 10, 2026: "a way to easily see when jobs are awaiting second payment", "payment options are a checkbox for the technician on site", "If someone doesnt pay - invoice is past due texts, call, mail a letter. Easily done", "Find a way to ask for a google review")
Sidebar → **Payments** (`payments`, `payments_board()`): past due (due longer than `past_due_days()`, Setting `past_due_days`, default 14;
`JobInvoice.due_at` is set whenever an invoice becomes due, `due_since` falls back to sent/made), awaiting the next payment (paid once, more
owed), due, and completed jobs from the last `REVIEW_DAYS` not yet asked for a review. Every action is a person's: **Email a reminder** shows
the words (`reminder_text`) and emails only on Send (`payment_reminder`); **Text** gives the words and an `sms:` link for the person's own
phone, then "I texted them"; **Call** a `tel:` link and a note; **Letter** a printable letter (`payment_letter`) then "I mailed it"
(`payment_log`). The review request (`review_request`, `review_text`, `review_url()` = Setting `google_review_url`, shared with the Reviews
page) is emailed on Send or noted as texted / asked in person / not asking. Each is a `PaymentFollowUp` (email · text · call · letter · onsite
· review) shown as the invoice's history. **On site**: the time clock's running visit shows the job's next invoice (`next_invoice`) with
"I collected this payment" + Check / Cash / Card (`collected_on_site`): paid, noted "Collected on site by …". `tests/test_payments_followup.py`.

## Yearly generator plans (1.71.0, the user's notes, Dec 10, 2026: "Within jobs that will be generator recurring yearly payment plans can be setup")
A job's **Yearly maintenance plan** panel (`_job_plan.html`, `#plan`) starts one `MaintenancePlan` (Bronze · Silver · Gold · Platinum from
`MAINTENANCE_PLANS` with `PLAN_VISITS`, or Custom; `save_plan`; one active plan per job, changed in place; Stop keeps it with its charges,
never deleted). A year is billed as a `PlanCharge` (due · paid · void, numbered `<job>-P<n>`) that only the office makes (`plan_charge_make`,
`make_plan_charge`: from `PLAN_BILL_AHEAD` days before `next_due`, which then moves a year on; or "Make the first year's charge now" when
starting), emails only on Send (`plan_charge_send`, `plan_charge_text`, `send_client_email`) and marks paid by hand (`plan_charge_paid`).
Payments → Yearly plans (`plans_board()`) lists the years ready to bill and the unpaid charges. Nothing bills or sends by itself.
`tests/test_yearly_plans.py`.

## Jobber on a timer, and Send to Jobber (1.72.0, the user, Dec 10, 2026: Jobber pulled more often; "dont ever ... write to jobber. always require approval for now")
Settings → Jobber → **Update from Jobber by itself** (`jobber_auto_save`, Setting jobber `auto_hours`, `JOBBER_AUTO_CHOICES`, off by default):
`jobber_poll` (before_request, at most every `JOBBER_LOOK_EVERY`) starts the same read-only Update from Jobber (`jobber_auto_start`,
`jobber_auto_due`, Setting `auto_at`) in a thread when due. **Changes for Jobber** (`jobber_changes(data)`, from the last pull's file): clients
edited here after their last pull whose name, company or billing address differ from Jobber's (email/phone are shown to change in Jobber by
hand). Send to Jobber needs the tick and sends only what Jobber's `ClientEditInput` takes (`Session.input_fields_of`); every try is a
`JobberWrite` (sent · failed, Jobber's words, who). "Keep it here only" marks the edit handled (Setting `handled`, client id → updated_at)
and never calls Jobber. The Jobber app needs write access to Clients for Send to Jobber. `tests/test_jobber_send.py`.

## QuickBooks, read only (1.73.0, the user's notes, Dec 10, 2026: QuickBooks connection and reconciliation; "always require approval for now")
Settings → **QuickBooks** (`quickbooks_page`): connect an Intuit developer app (`quickbooks_keys` → Intuit's sign-in, `quickbooks_callback` keeps
`qb_realm`, `qb_company`; keys and tokens in billing settings, the secret and tokens encrypted; `qb_mode` production · sandbox). **Read
QuickBooks now** (`quickbooks_read`, a person's press, after a commit) reads customers, invoices and payments (`quickbooks.read`: SELECT queries
only, `MAX_PAGES`) into `instance/quickbooks/read-*.json` (`QB_KEEP`). The page compares them with Power House's due and paid `JobInvoice`s and
`PlanCharge`s (`qb_ours`, `qb_compare`, `quickbooks.match`: the same number first, else the same customer and total): paid here but open
in QuickBooks, paid in QuickBooks but not here, missing on either side. **Nothing is written to QuickBooks and nothing is marked paid by the
comparison**; `quickbooks.py` has no write (GETs to the API, POSTs only to Intuit's token address). Intuit is called only from `quickbooks.py`
(tests replace `quickbooks.TRANSPORT`). `tests/test_quickbooks.py`.

## A Service's options (1.74.0, the user, Dec 11, 2026: "each service should have options that you should be able to swap between or duplicate an option to a second option that would have slightly different parts. and then each option gets a sort order ir 10 20 30 so that the auto quoter would know that one is more premium than the other")
Each option is a whole `Service` (its own parts, labor, tools, steps, drawing); options share `Service.option_group_id` (the first one's id;
NULL = no other options) and carry `option_name` and `option_sort` (10 · 20 · 30, higher = more premium, 0 to `OPTION_SORT_MAX`). Read them only
through `service_options(service)` (sorted by sort, then id) and `option_label`. The service page's Options panel (`_service_options.html`,
`#options`) swaps between them and makes **＋ New option from this one** (`new_service_option`: `copy_service`, sort = the highest + 10; the first
time the Service becomes "Standard", 10); the editor sets the name and sort (`option_sent`); "Take this one out of the options"
(`leave_service_options`) never deletes. Plain Duplicate (`duplicate_service`) still makes a separate Service. **Caden** sees `option_group`,
`option` and `option_sort` in SERVICE_LIBRARY and is told the upper tiers take the higher options; `order_service_options` enforces it (a higher
tier never uses a less premium option of a group than a lower tier). A draft quote's Service line swaps to another option of its Service
(`swap_line_option`: priced from that option, this quote's part changes to the old one cleared). `tests/test_service_options.py`.

## Generator sizes on a Service (1.75.0, the user, Dec 11, 2026: "if the service is generator related to be able to change or swap materials from 14kw to 20kw to 26kw")
`GENERATOR_KW` (14 · 20 · 26). A Service gets the size switch only when a part's name says a size (`name_kw`: "20 kW", "20kW", "20RCA") or it
has a size option (`is_generator_service`). Changing size is `resize_plan`: each part whose name says the size, and the breaker that is the
current size's generator breaker (`generator_breaker`, Kohler's from `generators.MODEL_BY_KEY`), is renamed for the new size (`resize_name`) and
looked up on the Pricing Sheet by exact name (`sheet_item_named`); a part with no match is KEPT and named, never guessed. On a draft quote's
line (`resize_line_generator`): the Service's option of that size when it has one (`size_option`, `_swap_line_to`), else this quote's parts
swapped (QuoteLineParts), quantities kept, the quote's messages say what was swapped and what wasn't found. On the service page ("＋ Make the
20 kW size", `make_generator_size`): a size option (`copy_service`, option name "20 kW", sort kW × 10) with its parts' Pricing Sheet links
swapped. `tests/test_generator_sizes.py`.

## A Service line looks like a Service (1.76.0, the user, Dec 11, 2026: "when it says its listing a service, that should appear differently, it should show total cost, and total hour rate for that service and a drop down arrow to show all the parts in that service")
On a draft quote's option editor a line from the Services library (`line.service_id`) is drawn as `.service-line` with
`_service_line_head.html`: a Service badge, its total, its labor hours (and what they come to at the line's rate), how many parts, and a
▸ arrow (`<details class="svc-line-head">`, closed) that lists every part (`line.part_rows`, quantity × the line's multiplier) with parts
and labor totals. `tests/test_service_line_look.py`.

## Services first, their parts edited in place, removing an option, Pricing Sheet picks for a new line (1.77.0, the user, Dec 11, 2026: "keep all services even the ones i manually add at the top of the option", "edit all the items in the service which only edits it for the quote not the actual service", "remove an option during the quote editing", "when adding line items i want to be able to see existing pricing sheet materials below to select. but if its not in the pricing sheet thats fine to")
`QuoteOption.lines` is ordered Service lines first, then by position (the relationship's `order_by`), so every page lists them first.
The parts under a Service line's arrow are edited there (`_service_line_head.html`): the fields sit inside the option's own form, so each
names `form="svc-parts-form-<line>"`, a hidden form drawn once after the option's form, posting to `save_line_parts` (this quote's
QuoteLineParts only; the Service never changes); it comes back to `?open_line=<id>#svc-line-<id>` with the arrow open. The price list's
old parts editor is a link up to it. **Remove this option**: the draft's option editor (`remove_draft_option`, asked first) and the
manual editor (`then=remove-<id>`), both through `remove_quote_option`: never the last option, never one a `JobAgreement` or
`JobMaterialOrder` points at (`option_held`); the rest are renumbered and `option_count` follows. **Add another manual line** searches the
Pricing Sheet as it is typed (`find_pricing_items?items=1`, with each item's `labor`): a pick (`new_line_item`) prices the line from the
sheet (`price_line_from_item`); anything else is added as typed, as before. `tests/test_quote_services_first.py`.

## Kohler's price list on the Pricing Sheet (1.78.0, the user, Dec 11, 2026: "on the pricing sheet id like to be able to uplaod this document to add / update kohler generator pricing to the sheet")
Pricing Sheet → **Upload Kohler's price list** (`#kohler`, `kohler_upload`: .xlsx only, read with the standard library by `pricelists.read_xlsx`
/ `kohler_rows`: US Generators, US ATS, Generator_Accessories, Aftermarket_Parts; Canada's tabs are skipped). The person picks the price column
(`KOHLER_PRICE_CHOICES`: List · Net · MSRP · MAP; an empty column falls back to Net, which the multiplier never touches), a multiplier, and
whether aftermarket parts only update items already on the sheet (`KOHLER_PARTS_CHOICES`). Nothing changes on upload: the plan is kept in
`instance/pricelists/kohler-<token>.json` (`KOHLER_KEEP`) and shown by `kohler_review` (to add · price changes · same · left out). An item is
matched by its Kohler part number (`SupplierPartNumber` Kohler, a "(PART)" name tail, or `cooper_part_number`; `kohler_existing`). **Apply**
(`kohler_apply`) writes only the ticked rows, once: a change sets the price only (name, labor, category kept) and records Kohler's part number;
a new row is a PriceItem with its category and part number. Nothing is ever deleted. `tests/test_kohler_prices.py`.

## The quote saves by itself; one card for a Service with options (1.79.0, the user, Dec 11, 2026: "you should have to click save this option when you keep doing manual changes on generate quote. just always save after something is done. remove this line should be a button not a check box", "if a service has 2 options on it dont show it as 2 services ... the options are visible once youre inside the service")
A draft's option form (`form[data-autosave]`) and each Service line's parts form save by themselves (the script before the new-line picker in
`quote_assistant.html`): a field saves when it is left (`change`), a new line or a new part once its row is left with a name typed (or ＋ Add
this line), ✕ Remove this line / ✕ Remove (buttons: `delete_line_ids`, `part_remove[]`, asked first) and Enter save at once; saves go one at a
time with `X-Autosave`, answered by `autosave_reply` (JSON; a plain post still flashes and redirects). After a save the page is read again (one
GET) and every `[data-live]` figure is copied in place; a line added, removed or moved (`sig`) reloads in place. The Save buttons stay in the page
for no-script use (`data-autosave-button`, hidden). Saving again and again notes "Manual option edit" once. **The Services library** lists a
Service with options once (`library_cards`: the group's first Service, its name, "N options"); the options are inside the Service.
`tests/test_quote_autosave.py`.

## The Pricing Sheet's search in the database; slow pages written down (1.79.1, the user, Dec 11, 2026: "searching an item needs to take 2 seconds", "when editing a pricing sheet material it takes 5 mins to save. it should take 2 seconds")
`pricing_sheet` never loads every match: every word typed must be in the name, a part number or a supplier (any order); the database counts,
sorts (`PRICING_SORTS`, confirmed items first when searching) and pages it, and only the page's rows are loaded (`specs_json` deferred). Only
Review duplicates loads them all. Every page slower than `SLOW_SECONDS` is written to `instance/slow-pages.jsonl` (`_record_slow_request`,
with what else this server was running, `_IN_FLIGHT`; the last `SLOW_KEEP`) and listed on Settings → Bug Reports → **Slow pages**
(`slow_pages()`). `tests/test_pricing_search_fast.py`.

## Store in memory (1.80.0, the user, Dec 11, 2026: "on a quote that i have saved ... "store in memory" button so that our ai can see what was described, what was produced, how the final client facing wording looks, etc to help fix future quotes generated")
A saved quote's page (`quote_presentation`, `#memory`) stores it for Caden (`store_quote_memory`: one `QuoteMemory` per quote, updated when stored
again; an optional note from the office): `quote_memory_parts` keeps what was described (the job's request, what the office said, never the
"Manual option edit" notes; the site visit), what was built (each option's lines and quantities) and what the client read (titles,
descriptions, bullets, information lines, introduction, scope, exclusions), NEVER a price, plus `words` to find it. Caden's build
(`build_ai_quote_response`) gets `memory_prompt(quote_memories_for(job, quote, …))`: the same kind's stored quotes sharing at least
`MEMORY_MIN_SHARED` words with the job, the closest `MEMORY_PICK`, each cut to `MEMORY_CHARS`; no AI call is added. "Stop using it as an
example" (`forget_quote_memory`) only sets `active` False. `tests/test_quote_memory.py`.

## A Service's typed parts go on the Pricing Sheet (1.81.0, the user, Dec 11, 2026: "when adding items in a service on the services page, if they dont exist in the pricing sheet they should be added, that is like the only spot where a manual enry can just be added straight to the pricing sheet")
`populate_service_from_form`: a part not on the sheet (no pick, no duplicate by `find_duplicate_price_item`) becomes a PriceItem with the price
typed (General, "Added from the Service …"); a row renamed from a picked item whose price box still shows that item's price starts at $0.
A part matching one of Cooper's Unconfirmed items confirms it (`confirm_sheet_item`). The page says what was added / confirmed
(`flash_sheet_additions`). This is the one place a typed part goes straight onto the Pricing Sheet. `tests/test_service_sheet_add.py`.

## Adding an item is instant; paste a list (1.82.0, the user, Dec 11, 2026: "adding a new pricing sheet item should be instant not take forever. also add a little chat bot for bulk adding where i can paste a bunch of materials and prices and it goes to a review the proposed and adds them")
The duplicate check (`find_duplicate_price_item`) no longer reads every item: it looks up indexed keys kept on every row by the `before_flush`
hook `_sheet_keys_before_flush` (`PriceItem.dup_key` = `duplicate_name_key(name)`, `PriceItem.part_key`, `SupplierPartNumber.part_key` /
`supplier_key`); rows written without the hook (bulk inserts, older rows) are filled by `fill_sheet_keys` (boot, and before each check, inside
the caller's transaction). Never compare names or part numbers by reading every item again. Pricing Sheet → **Paste a list** (`#paste`,
`paste_list`): a paste or a message about the proposed rows is ONE AI call when sent, after a commit (`paste_rows_by_ai`, `PASTE_SCHEMA`,
`powerhouse_paste_items`, never a price invented, given the sheet's categories, never the sheet), else `paste_rows_by_rules`; the conversation and
rows are kept in `instance/pricelists/paste-<token>.json` (`PASTE_KEEP`) and shown by `paste_review` (each row new · change · same · noprice ·
twice, editable; `paste_rows_from_form` reads the table as left). Nothing is written until **Add the ticked rows** (`paste_apply`, once): a new
row becomes a PriceItem; one already on the sheet only gets its price (and a part number given), Cooper's Unconfirmed one is confirmed. Never
deletes. `tests/test_pricing_paste.py`.

## A Service's time from its parts (1.83.0, the user, Dec 11, 2026: "within a service the total labor hours to be a calculation of all the parts and materials with their time per whatever ... dont delete the labor hours i have typed for each service just call it like proposed time and the calculated one actual time")
`Service.estimated_labor_hours` is the **Proposed time** (kept as typed); `Service.calculated_labor_hours` is Σ each part's quantity × its Pricing
Sheet item's `labor_hours_per_unit` (`ServiceItem.current_labor_hours`; `parts_without_labor` names the ones with none). What a quote charges is
`Service.labor_hours`: the proposed time until the Service's switch **Quotes use the calculated time** (`Service.use_calculated_labor`, saved only
when the form carries `labor_sent`, copied by `copy_service`) is on. Read `labor_hours` for pricing, never `estimated_labor_hours`. Switched on, a
quote line with its own parts (`reprice_service_line`) is Σ those parts' quantity × labor, so a part removed on the quote takes its time with it;
switched off it is the proposed time plus what changed, as before. Each part row of the Service form has **Labor hr / unit** (`item_labor[]`):
a number typed there is kept on the part's Pricing Sheet item, blank changes nothing; the form's calculated time follows the boxes as typed.
The Service page and a quote's Service line show both times and which one is charged. `tests/test_service_labor_calc.py`.

## The same line item, edited on every option (1.84.0, the user, Dec 11, 2026: "when i saved a quote and am manually editing the presented line items, if i edit a line item that is the exact same as another line item on 4 options, edit those ones too")
In the manual editor (`edit_saved_quote`) every presented line item box posts what it said when the page opened (`option_bullets_was_<id>[]`,
the hidden box right after it; a new row's is empty). `same_line_edits(quote, form)` is the one place this is decided: a line changed on one
option (not emptied) changes the exact same line (whitespace aside) on every other option where it is still as it was; a line changed two
different ways is kept as typed on each; emptying a line never spreads; a post without the old wording spreads nothing. The page follows as it is
typed (the script before the drag script: `same-line-followed`, "Also changing the same line item on …") and says after saving which options
followed. Beautify's rewrites spread the same way on Save. `tests/test_quote_same_line_edit.py`.

**1.84.2 (the user, Dec 11, 2026: "i think that should be a check box or something because now its causing some issues")**: it happens only
while **Also change the same line item on the other options** (`same_line_spread`, above the options, never ticked when the page opens) is
ticked: unticked, `same_line_edits` and the page change only the option typed in; unticking puts the lines that followed back.

## A Service saves in a second (1.84.1, the user, Dec 11, 2026: "when i click save changes on a service it saves for over 15 minuets ... its when i change the materials labor time ... it should take 1 second")
A Service save read every other Service: the duplicate-name check loaded every Service with its parts (`Service.query.all()`), and every
Pricing Sheet item loaded all its Service links up front (`PriceItem.service_links` was `selectin`), so a common part dragged in every Service
using it. The name check reads names only; `service_links` loads only when read (`lazy="select"`); the Pricing Sheet page asks for its rows'
links at once (`selectinload`). Never make a Pricing Sheet item load what uses it by default again. `tests/test_service_save_fast.py`.

## Confirm the kind and the number of options first (1.85.0, the user, Dec 11, 2026: "in generate a quote make the number of options selector and the residential commercial selector to popup on screen and make you confirm what it is before any quoting can be done. you cant click off the popup you have to confirm")
A draft with nothing built whose setup nobody confirmed (`quote_needs_setup`: draft, `Quote.setup_confirmed_at` empty, no options) opens Generate
quote under a modal popup (`dialog.quote-setup`, `data-quote-setup`, `showModal()`; Escape and clicks outside do nothing): Residential or
Commercial (Commercial suggests 1 option, Residential 6) and how many options, then **Confirm and start quoting** (`confirm_quote_setup`, sets
both and `setup_confirmed_at`). Until then the server refuses Caden's message, Rework and Read the bid documents (`SETUP_FIRST`). A started-over
draft asks again; drafts built before 1.85.0 are never asked. The toolbar's switches still change either afterwards. Tests not about the popup
call `harness.skip_quote_setup(m)`. `tests/test_quote_setup_popup.py`.

## A start reads only what it fixes (1.86.0, the user, Dec 11, 2026: "in generate quote and i start typing to search why does it take 2 mins to start showing results. it should be instant", "when i click use this it should be instant it shouldnt be loading for 2 mins")
Every start of the site (each worker, each deploy) read EVERY Pricing Sheet item with a Cooper part number with its specs and part numbers, every
job, every draft's lines and every Service part, to fix the few that needed it: about 1 GB and 7–20 s per worker on a sheet holding Cooper's
catalog, so pages waited while workers started again. The boot fix-ups now ask the database for only the rows still needing them (an item with no
Cooper `SupplierPartNumber` by `part_key`/`supplier_key`, `Job.job_number` NULL, draft lines with `material_unit_price` NULL, Service parts without
a `pricing_link`) and still fix them. Never load a whole table at start again. The quote's Find it box sends one search at a time and draws only
the answer for what is typed now. `tests/test_boot_fast.py`.
**Also 1.86.0** (the user: "when i remove something from a service it shouldnt refresh the page and take me back to the top and close the service. i need
to stay exactly where i was"): ✕ Remove on a Service's part on a draft takes the row off in place (`dropPart`: the rows left are numbered again,
their `data-live` keys too), saves without a reload and copies the figures in; any reload the autosave still makes (`keepAndReload`) reopens every
open arrow and keeps the place (`keep-open`). **Option tabs** (the user: "tabs like on a book that say all the options"): a draft with more than
one option has `.option-tabs` fixed on the right edge, one `[data-option-tab]` per option (its tier colour), a click scrolls to it
(`.draft-option` `scroll-margin-top`), the option on screen gets `is-here`; off below 900 px and in print. `tests/test_option_tabs.py`.
**A Service line's typed labor (1.86.0, the user, Dec 12, 2026: "when its showing me labor hours for a service line item, i want to be able to edit
that number ... even though it says it saves it doesnt save")**: it saved, then any part change (`reprice_service_line`) put the Service's time back.
A labor time typed in a Service line's Labor hr / unit is kept as `QuoteOptionService.labor_typed_hours` and `reprice_service_line` uses it; the parts
table says "typed on this quote" with **Use the Service's time** (`reset_labor` to `save_line_parts`); a swap to another option clears it. The
autosave's refresh also updates each line's Material / unit and Labor hr / unit boxes (unless being typed in), so a later save never sends old
figures back. `tests/test_service_line_labor.py`.

## A part off every option (1.87.0, the user, Dec 12, 2026: "within a service when editing the materials ... remove this item from all options meaning every option that has that service in it gets that item removed")
Under a Service line's arrow each part also has **✕ Remove from all options** when another option of the quote has the same Service or another
option of it (`QuoteOptionService.same_service`, `other_options_with_service`). It posts to `remove_part_everywhere`: on every such line the same
part (`same_part`: the same Pricing Sheet item, else the same name) comes off this quote's parts (QuoteLineParts; the Service never changes) and
the line is priced again (`reprice_service_line`); a line's last part is never taken; the quote's messages say where it came off. The page asks
first, then reloads in place (`keepAndReload`). `tests/test_remove_part_all_options.py`.

## The office's client-facing wording (1.88.0, the user, Dec 12, 2026: "for a material in the pricing sheet and on services ... a section for quote client facing wording ... if the ones being pulled from the materials are the same it will remove its own wording in place of our own ... when a service is added manually after the quote is generated it will add those client facing lines to the quote as well")
A Pricing Sheet item has ONE line (`PriceItem.client_line`, its profile's "Client-facing wording"), a Service many (`Service.client_lines_json` /
`client_lines`, the Service form's section, `client_line[]` saved only when the form carries `client_sent`; copied by `copy_service`).
`apply_client_wording(quote)` puts them into each draft option's bullets: the sources are its Service lines, their parts' items and its Pricing
Sheet lines (`wording_sources`, one query for the items); a line Caden wrote that says the same thing (`wording_matches`: of its telling words,
`wording_words` = not `WORDING_WEAK`, five-letter stems, `WORDING_SAME` short forms, at least `WORDING_SHARE` are in the office's line or the
Service's / item's name) is replaced by the office's, others like it taken out; no match = added at the end. Each source goes in once per
option (`QuoteOption.client_wording_json`: sources and lines), so a line the office deletes stays deleted. It runs from
`put_options_in_price_order` (every change to a draft's lines), `after_caden_build` and `use_service_for_missing`; the quote page reloads in
place when it added lines (`data-wording` in `sig`). No AI call. `tests/test_client_wording.py`.

## Quote versions (1.89.0, the user, Dec 12, 2026: "start a second version of the quote, or third etc. and then if there is a newer version and you happen to click on an old one to present a little popup says YOU ARE ENTERING AN OLDER VERSION OF THE QUOTE do you want to continue? any new version of a quote does not edit or alter anything of an old quote from that job")
**＋ Start a new version** (the presentation) and **＋ New version** / **＋ New version from this** (the job's Quotes) post to `new_quote_version`:
`copy_quote_version` makes a new draft that copies the version's settings, proposal, options, lines, their parts and its bid documents' rows,
numbered `next_revision(job)` (above every version the job has; new drafts are numbered the same way), `Quote.from_quote_id` = where it came
from. The old version is only read, and nothing done on the new one touches it. Refused while the job has a draft with work in it
(`quote_has_work`). A version is older when the job has a later version with work in it (`newest_version`; an empty draft never counts): its
presentation and manual editor open under `_older_version.html` (a modal: "YOU ARE ENTERING AN OLDER VERSION OF THE QUOTE", Yes continues,
No opens the newest; it can't be clicked or escaped away; moving between that version's own pages doesn't ask again).
`tests/test_quote_versions.py`.

## Residential or commercial on the job (1.90.0, the user, Dec 12, 2026: "when creating a job or editing one, it should be selected if it is residential or commercial ... the generator section ... would show the residential options ... when you click generate a quote for that job it selects residential or commercial based on that job type")
`Job.kind` ('' not said · residential · commercial, `JOB_KINDS`): the job form asks it (radios, required in the browser; the server requires
it only when the form carries `kind_sent`, so older posts and Take a call / Jobber jobs still save; a job not said shows "Residential or
commercial?" on its page). Generate quote's new draft starts on the job's kind (commercial: 1 option) and the setup popup has it picked
(`draft_quote_for`); confirming the popup marks a job not said yet (`confirm_quote_setup`). The Yearly maintenance plan panel offers
`plan_levels(job.kind)`: commercial = the SASD levels (`MAINTENANCE_PLANS`), residential = the office's own (`residential_plans()`, Setting
`residential_plans`, edited on Payments → Residential yearly plans, `residential_plans_save`, at most `RESIDENTIAL_PLANS_MAX`), not said = both;
`save_plan` accepts only that kind's levels or Custom. The four plan Services are commercial-only (`maintenance_plans_commercial_once`, only
those still on 'both'). `tests/test_job_kind.py`.

## Reviewed quotes, Recently quoted, today's presentations (1.91.0, the user, Dec 14, 2026: "Add a way to see recently quoted and add a "reviewed" option for quotes so that in the dashboard saved quotes can be shown as needing reviewed. Reviewed quotes that need scheduled go on a separate spot as well. All quotes marked reviewed automatically get stored in memory ... if there is any quotes being presented scheduled that day they show up individually on the dashboard")
A saved quote is marked **✓ Mark reviewed** (`mark_quote_reviewed`: `Quote.reviewed_at`, `reviewed_by_user_id`) from the presentation, the dashboard or
Recently quoted; marking it stores it in Caden's memory (`remember_quote`, the same as Store in memory, its note kept). Taking the mark off
(`unmark_quote_reviewed`) leaves the memory (Stop using it as an example takes it out). Sidebar → **Recently quoted** (`recent_quotes`, `/quotes/recent`,
the newest `RECENT_QUOTES`, All · Needs review · Reviewed). The dashboard (`dashboard_quotes`, only with view_quoting; each job's newest version,
`DASHBOARD_ROWS` each, archived jobs never): **Presenting a quote today** (each job with `quote_presentation_at` today, Pennsylvania's day, its time
and Present version N), **Needs review** (saved, not reviewed, job in `QUOTE_STAGE_STATUSES`), **Needs a day to present** (reviewed, job in
`TO_SCHEDULE_STATUSES`, no presentation day from today on; **Set the day** = `set_presentation_day`: the job's `quote_presentation_at`, a job not
presented yet → quote_scheduled). Rows are `_quote_row.html`. No AI call. `tests/test_quotes_reviewed.py`.

## The job board in schedule order; today's jobs on the dashboard; a new job starts with the checklist (1.92.0, the user, Dec 14, 2026: "Jobs on the job screen in all tabs should be top down based on when they're scheduled. And jobs scheduled that day should be on dashboard as well. Also on iPhone screens the jobs extend wayyy past the screen width wise. Also if a job is created and no quote or anything starting an on site checklist should be at the very top")
`/jobs` sorts the open tab's jobs with `order_by_schedule` from `board_dates` (two queries for any number of jobs: each job's site review,
quote presentation, run of work days (not for a job whose visits came from Jobber, as on the schedule) and visits not done, in
Pennsylvania's time). Open tabs: from today on, soonest first; then jobs whose days have all passed, latest first; then no day, newest
first. Completed and Archived: the last scheduled day, newest first. Each row shows the day it is sorted by (`job.board_when`); on a phone
under the job, never hidden. The board's lists are `grid-template-columns: minmax(0, 1fr)` (a nowrap address had sized the grid past the
screen). The dashboard's **On the schedule today** (`dashboard_schedule`, `#scheduled-today`) is `schedule_events` for today, open jobs once
each, everybody's for `view_all_schedules`, else the person's own; presentations stay in their own card when the person sees quotes.
A job's page puts **Onsite inspection** first (`onsite_first`, `.onsite-first`, Start checklist as the main button) while the job is at New
request / Assessment scheduled with no checklist, no Jobber quote and no quote with work; otherwise it stays where it was.
`tests/test_jobs_schedule_order.py`.

## The Pricing Sheet's search reads an index, never the sheet (1.93.0, the user, Dec 14, 2026: "searching something on the pricing sheet takes hours to load. ive brought this up before. why do you not fix things the first time. it should be INSTANT")
1.79.1's fix was timed on a fast disk with small rows and passed; on the live sheet every PriceItem row carries Cooper's spec sheet (about
1 GB) and each search still read every row twice (count + page), plus once each for the Unconfirmed count and the lists, from PythonAnywhere's
disk. `pricing_sheet` now filters, counts and sorts `db.session.query(PriceItem.id)` on columns of the covering index `ix_price_item_find`
(active, category, name, cooper_part_number, unit, price, labor_hours_per_unit) and the supplier numbers' `ix_supplier_part_number_find` /
`_supplier` (supplier and part-number matches are `PriceItem.id.in_(…)`), then loads only the page's 50 rows by id (specs deferred).
Never filter or sort that page on a column outside the index, and never select whole rows before the page is cut. The indexes are made at
start (a busy database skips it to the next start). `tests/test_pricing_search_instant.py` measures the bytes a search reads from the file and
checks the database's plan never walks the items' rows: a speed test must measure what is read, not only seconds on this machine's disk.

## The quote's Find it box reads a search table (1.94.0, the user, Dec 14, 2026: "when searching for pricing sheet items on generate quote where it wants me to fill it in. that search takes half an hour for any items to appear. this needs to be instant")
`find_pricing_items` (Needs a price's Find it, the manual line picker, a job's materials, the Service form) searched name, part number, category and
`specs_json` with LIKE, reading every item's row (Cooper's spec sheets, ~1 GB live) on every search. It now searches `price_item_find` (one row per
item, rowid = its id: `find_text` = name, Cooper and supplier part numbers with and without dashes, category, the sizes found in the name and specs,
then the specs' values, lowercased, at most `FIND_TEXT_MAX`; plus name, part, category, price, active, unconfirmed, name_len): FTS5 with the trigram
tokenizer where SQLite has it (`text LIKE '%box%'` reads the index), else a plain small table (`make_find_table`, `find_table_kind`).
`find_sheet_candidates` / `find_sheet_exact` (the indexed `dup_key`, `part_key`) give light rows to `rank_sheet_search`; only the 20 shown are
loaded, specs deferred. The table is kept by the ORM (`_find_after_flush`: an item added, changed in `FIND_FIELDS` or removed, or a supplier part
number, refreshes its row in the same transaction); a bulk UPDATE must call `refresh_find_rows(ids)` (move-selected does). Items not in it yet
(id above Setting `price_find_upto`) are filled by the search when few (`FIND_SYNC_GAP`), else in the background (`start_find_filler`, one worker
by `price_find_claim`, started from `find_table_poll`, never at import) while searches read the sheet the old way; items changed while an older
build ran are refreshed after start (`price_find_checked` → `price_find_stale_from`, index `ix_price_item_updated_at`). Never search the items'
rows or specs from a search box again. `tests/test_quote_find_instant.py` measures the bytes a search reads and the plan.

## Split an item, a line on every option, a new line on every option (1.95.0, the user, Dec 14, 2026: "Sometimes when the generate quote gives things that need a pricing sheet item it should really be a couple things, you should be able to split it into 2", "Update a line item on all quote options if need be like price or labor, so when editing a line item it should ask if you wanna update all options with this line item", "Be able to in generate quote add an item to all options")
**Split it** (each Needs a price card, `details.split-item`, `split_name_<i>[]` / `split_per_<i>[]` in the panel's form → `split_missing_item`): the
card's lines on every option (`missing_lines_for_key`, the card's grouping, shared with Type it in) are replaced in place by 2 to `SPLIT_PARTS_MAX`
items, each quantity = the original's × "Each", mark-up kept, positions renumbered; each still needs a price (nothing priced or added to the sheet).
**Update all options**: a line that is on other options too (`same_line_elsewhere`: the same Service, else the same Pricing Sheet item, else the same
name; `QuoteOptionService.same_elsewhere_tiers` → `section[data-same]`) asks after a change of its name, quantity, material, labor, mark-up or price
source (`askSame` in the autosave script, `[data-same-ask]`); only **Update all options** posts `line_to_all_options` (field, value, `was_name` for a
rename), which sets that figure the way the option editor does (`set_line_field`, `LINE_FIELDS`) on the same line of every other option; **Just this
one** changes nothing else. **Add it to every option** (`new_line_all` on Add another manual line, when there are 2+ options): `edit_quote_option`
adds the line to every option through `add_manual_line` (a picked or matched Pricing Sheet item prices each). `tests/test_quote_split_all.py`.

## Option tabs on the manual quote editor too (1.96.0, the user, Dec 14, 2026: "Manually editing the quote should show the tabs on the side of the screen of the options to auto scroll to just like doing the quote")
The book tabs (1.86.0) are one partial, `_option_tabs.html` (`tab_options` in the page's order), included by Generate quote's draft and the manual
editor (`quote_manual_edit.html`, its options top first: `quote.options|reverse`); `.saved-option-editor` has the same `scroll-margin-top`. A tab
follows its option's name as it is typed (`option_tier_<id>`). `tests/test_option_tabs.py`.

## Options at least two things apart (1.97.0, the user, Dec 14, 2026: "Options can never just add 1 thing as you go up ... if i say i want 6 options but when you build it each option only adds one thing it should prompt you and say hey everything is only different by one item and offer to just reduce the number of options so that there is at least 2 different things between them or ask you what should be done about the issue")
Each draft option is compared with the one below it (`option_changes`: lines by `same_line_key`; an item added, removed, swapped for another
or a different quantity is one change each); fewer than `OPTIONS_APART_MIN` (2) is a thin step (`options_apart`, options without lines left
out, drafts only). The draft shows `#options-apart` saying which and what each adds, and changes NOTHING by itself; it offers **Keep N options**
(`fewer_options_plan`: from the lowest up, an option less than two changes above the last one kept is left out, the top kept over the one below
it when it can be → `keep_fewer_options`: `remove_quote_option` for the rest, `TIERS_FOR` names for the new count while every name is a standard
one, and a message so a rework keeps the count), **Ask Caden to make them more different** (`OPTIONS_APART_ASK` sent as the office's message:
the AI only when pressed) and **Keep them as they are** (`Quote.options_apart_ok` = `options_apart_signature`, back once the lines change).
Caden's residential prompt also says each tier adds or upgrades at least TWO things. `tests/test_options_apart.py`.

## What each option adds; the site visit step by step (1.98.0, the user, Dec 14, 2026: "Within manual editing of a quote Add descriptions one sentence within the option highlighting the differences from the tier above it. Highlight the differences in the list. AI should do this after manual changes are saved", "On site checklist needs to be a step by step process, what does the client want done. Why do they want it done, Move to checklist for additional things / help build options, what did you observe about what the client wanted that will maybe be a challenge")
Each option of a saved quote has ONE sentence saying how it differs from the option one tier UP (**1.98.1**, the user, asked which way:
"Compare the tier above"; 1.98.0 compared with the tier down) (`QuoteOption.tier_diff_json`: text, `for` = `tier_diff_signature` (its line
items and the tier above's name and line items), `by` ai · rules · office; `tier_diff_text`); `QuoteOption.above` is the next more expensive
option (`below` the next cheaper), the top option has none. Its line items the tier above doesn't have (`bullet_marks`, by `bullet_key`) are
highlighted in the manual editor (`.saved-line-row.is-new`) and on the presentation (`li.is-new`); what the tier above has that it doesn't
(`left_out`) can't be highlighted in its list, so the sentence names it. The manual editor has the box (`option_diff_<id>`,
`option_diff_was_<id>`: a changed one is the office's, kept until the line items change). Caden writes them only after a manual save: the save
redirects with `?diffs=1`, and only then does the page (`_tier_diffs_script.html`, `[data-tier-diffs]`) post `write_tier_differences`: the due
options (`tier_diffs_due`), a commit, ONE AI call (`write_tier_diffs`, `TIER_DIFF_SCHEMA`, `TIER_DIFF_TIMEOUT`, kind, never running the option
down, a sentence with a price dropped), else `tier_diff_by_rules` ("Compared with Gold, this option leaves out …, and has … instead"). Opening a page never asks. **The site visit** (`onsite_checklist.html`) is `ONSITE_STEPS`, one on screen at a
time (Back / Next / the step tabs, `?step=`; one form, all saved together, saving comes back on the step): what they want done
(`OnsiteInspection.client_wants`), why (`client_why`, plus `client_priorities`), the checklist (home age, top sellers, the hotlist: things to
build options from), what may be a challenge (`challenges`, plus `observations` and photos). A post without those boxes keeps them. Caden's
build, the Observations, the job assistant, quote memory and the site tip (`_visit_words`) read them. `tests/test_tier_diffs_onsite.py`.

## The error page says what broke (1.98.2, the user, Dec 15, 2026: "Something went wrong ... It has been recorded for the office", "i get it every 30 seconds any page")
`json_aware_server_error` works out the words (`error_words`) and whether the person is an admin BEFORE it touches the database or the
disk, so an admin always reads what broke, even when `record_server_error` can't write the file ("could not be written" then; anyone
else is no longer told it was recorded when it wasn't). A full disk (`is_disk_full`: SQLite's "database or disk is full", errno 28/122)
is said plainly to everyone, JSON too. `tests/test_error_page.py`.

## Highlights picked by the office; "Same as Gold, except …"; every tool has a cost (1.99.0, the user, Dec 15, 2026: "when manually editing a quote select which things i want highlighted. and the options should read as if it were gold silver bronze. gold would say nothing, silver would say same as gold except XXXX, and bronze would say same as silver except XX. tools for services need to have a cost")
**Highlights**: each line item in the manual editor has a **Highlight** tick (`.hl-tick`, `[data-hl]` + the hidden `option_bullets_hl_<id>[]` "1"/"0", in
step with `option_bullets_<id>[]`; read only when the form carries `highlight_sent`). `save_highlights` keeps the picks as
`QuoteOption.highlight_json` (line item keys) only when they differ from what differs from the tier above; else NULL, so the option keeps
following its line items. `bullet_marks` (what the editor and the presentation highlight) = the picks, else `diff_marks` (what really differs:
what the sentence and `tier_diff_by_rules` read, never the picks). **The sentence** reads down the page: the top option says nothing (no box
unless one was typed before), each other option "Same as <above>, except …" (`TIER_DIFF_RULES`, `tier_diff_by_rules`; `TIER_DIFF_FORM`
"same-as" in `tier_diff_signature`, so Caden's 1.98 "Compared with …" sentences are reworded at the next save; one the office typed under 1.98
is kept while its line items are the same). **Tools**: every tool's cost counts, whatever its type (`ServiceTool.current_cost`; before only a
Rental's), set in the Tools library or on a Service's tool row (`tool_cost[]`, read only with `tool_cost_sent`, `tool_cost_typed`: blank changes
nothing), kept on the tool (`ToolCatalog.rental_cost`, the column's old name) for every Service using it; `Service.rental_total` is in
`material_total`, so the Service's price and its quote lines follow. `tests/test_highlights_tool_cost.py`.
**The office's wording when a line is added (the user: "when i add a material in a quote that has client facing words it is not adding them
... services also need to do the same thing")**: the option editor (`edit_quote_option`: Add another manual line, Add it to every option),
swapping a Service line's option (`swap_line_option`), the bid review, Find Cooper prices and the pricing repair now call
`apply_client_wording`, which flushes first (a line just pointed at an item or Service has no id until then). Any new place that puts a
Service or a Pricing Sheet item on a draft's line calls it (or `put_options_in_price_order`). `tests/test_client_wording.py`.

## Just a generator; reviewed quotes lead (1.100.0, the user, Dec 15, 2026: "on the quote page you should be able to select a check box that this quote is just a generator. it should then know to only really focus on building options on generator stuff. i guesss the important thing is to really use the marked reviewed quotes as guides for options etc")
`Quote.generator_only` is ticked on a draft (the toolbar's **Just a generator**, `set_quote_generator`, a message in the conversation each way)
or in the setup popup (`generator_only`, read only with `generator_sent`). Caden's build then gets `GENERATOR_ONLY_RULES` (every option is
generator work: size or model, transfer switch, load management, gas, pad, permits, start-up, maintenance; nothing else unless asked) and only
the generator Services (`generator_services`, `is_generator_work`: a generator Service or one whose name, category or description has
`GENERATOR_WORDS`; none = the whole library). Memory (`quote_memories_for`, one query): a quote the office marked reviewed ranks with
`REVIEWED_BONUS` shared words; on a generator quote the stored generator quotes (flag, or generator words in their title or request) come first,
reviewed first, no word minimum, `GENERATOR_MEMORY_PICK`; `memory_prompt` labels a reviewed one "REVIEWED BY THE OFFICE (a guide to follow
closely)". No AI call added. `tests/test_generator_only.py`.

## The site visit's generator questions; start from another job's quote; quote templates; KPN and COSTARS (1.101.0, the user, Dec 15, 2026: "first question is this a generator job, if no then continue on same track, if yes then whole home or partial home, how far from the house will the generator be, does it need propane tank, how far for the propane tank from the generator", "On a new quote I should be able to duplicate a quote from another job ... a pop can say would you like to make this quote a template ... a page on the sidebar called quote templates", "for commercial quotes, there needs to be check boxes to say if KPN number or COSTARS number ... Those number are stored in the settings page")
**The site visit** starts with "Is this a generator job?" (`ONSITE_STEPS` `generator`): Yes goes generator → the generator (`gen`: whole/partial
`GENERATOR_COVERAGE`, feet from the house, propane `GENERATOR_FUEL` need · has · gas, feet from the tank to the generator, why) → the checklist →
challenges; No goes generator → want → why → the checklist → challenges (the page's script hides the other steps and numbers the rest). The
answers are `OnsiteInspection.generator_json` (`generator`, `is_generator`; saved only when the form carries `gen_sent`,
`generator_answers_from_form`, `clean_feet`), said by `generator_visit_text` to Caden's build, the job assistant, Observations and the site tip.
A new draft on a job whose visit says generator starts as Just a generator (`draft_quote_for`). **Start from another quote**
(`_copy_quote.html`, in the setup popup and on an empty draft, `can_copy_into`): a template (`active_templates`) or another job's quote found as it
is typed (`copy_quote_lookup`, `COPY_LOOKUP_MAX`, no search on page load); picking one asks in a popup whether to make it a template (a name) →
`copy_quote_from` → `copy_quote_into`: its options, lines and parts and `COPY_QUOTE_FIELDS` into the empty draft (never over options), setup
confirmed, prices as they were, labor and travel at this quote's rate; the source is only read. **Quote templates** (`QuoteTemplate`: a name and
the quote it points at, copied as that quote is when used, `used_count`; `make_template`, one per quote): Sidebar → Quote templates
(`quote_templates`: rename, Take off the list = `active` False, Bring it back; never deleted), and a saved quote's **❏ Save as a template**
(`make_quote_template`). **KPN and COSTARS**: Settings → Commercial (`#contract-numbers`, `save_contract_numbers`, Setting `contract_numbers`,
`contract_numbers()`); a commercial quote's Proposal panel ticks either (`set_quote_contracts`, `Quote.show_kpn` / `show_costars`), and
`quote_contract_lines` puts them on the presentation, the client's page and what Caden writes the proposal from. No AI call added.
`tests/test_generator_visit_templates.py`.

## Permits & inspections, kept by area (1.102.0, the user, Dec 16, 2026: "a spot on each job that if it requires a permit or inspection sort of cehck boxes. and a way to say maybe who that inspector will be , if weve used them before etc. whats required of us, how much it will cost. Just sort of per area so if i fill out the information for a job in berwick, if i do another job in berwick i can see how much that will cost")
A job's **Permits & inspections** section (`_job_permits.html`, `#permits`, `save_job_permit`) keeps one `JobPermit` per job (never deleted):
Needs a permit / Needs an inspection, the town or township that issues it (`area`, default the job's city: a mailing city can sit in another
township), where it is (`PERMIT_STATUSES`), permit number, permit and inspection cost (`clean_cost`), inspection day, the inspector, notes.
An area is `permit_area_key(area, state)` ("Berwick", "Berwick Borough", "Berwick Boro" alike; a Township/Twp is its own; `STATE_NAMES`).
What an area requires of us and where to apply is ONE `PermitArea` per key, edited on any job there (saved only while `area_was` is the
key the boxes showed, so a changed area never takes the old one's words) or on Sidebar → **Permits** (`permits_page`, `permits_board()`:
jobs still waiting, every area with its costs, every inspector). The section shows the area's words, what the permit and inspection cost
last time (and the average, `cost_summary`) and the other jobs there (`area_jobs`, light rows, at most 12, never a whole Job). An `Inspector`
is a row (made from a job's "＋ A new inspector…" or the Permits page; `save_inspector`; off the list = `active` False, kept on their jobs);
"used before" is counted from the jobs naming them (`inspector_usage`, one query), never typed. Nothing is sent to anyone and nothing goes
on a quote by itself. `tests/test_permits.py`.

## A commercial quote beside its document; the materials list (1.103.0, the user, Dec 16, 2026: "commercial quote editing should be more like a document preview that takes the scope etc etc all information and creates a document on the right. and maybe seprately lists materials down below so that we can build a list")
On a commercial quote's Generate quote page the Proposal panel is two columns (`.proposal-doc-layout`; one column under 1100 px): the
boxes, and `_quote_document.html` (`[data-quote-doc]`, sticky): the client's document drawn from the saved quote (prepared for the
company, attn the contact, the job's address; title; proposal; `quote_contract_lines`; scope (`scope_blocks`); each option's title,
price and line items as `data-live="doc-option-<id>"`, so the autosave's refresh keeps the price current; exclusions). Typing draws the
boxes into it at once (the script at the end of `_quote_commercial.html`, the same point rule as `scope_blocks`); leaving a box saves the
proposal (`save_quote_proposal` answers `X-Autosave` through `autosave_reply`) and the saved document replaces the drawn one. It stays
paper in both looks (modern.css). **Materials list** (`_quote_materials.html`, `#materials-list`, under it): `quote_materials(quote)`, one
list per option, a Service line's `part_rows` × its quantity, a Pricing Sheet or typed line as itself, the same item (else name + unit) once;
our cost (`material_unit_price`, never the mark-up), never labor; a line without a price says so. Copy the list (tab-separated) and
`quote_materials_csv`. **＋ Add a material** (`add_quote_material`) goes through `add_manual_line` like Add another manual line (a picked
Pricing Sheet item from `find_pricing_items?items=1` prices it; a typed cost on a commercial quote; else the one strong match; else Needs a
price), notes it in the conversation and runs `apply_client_wording`. Residential quotes are unchanged. `tests/test_commercial_document.py`.

## A chosen option's price is the client's (1.103.1, the user, Dec 16, 2026: "When selecting what a client chose for a job option wise it should not ever tell me the price before tax. The same price displayed on the quote after tax toward the client is the only price ever")
On a job, an option is only ever priced as `QuoteOption.client_total` (the quote's tax folded in): the job page's "Which option did the
customer choose?" list and its Selected option, the job's analytics revenue (`job_money`) and what the job assistant is told. Never show
`option.total` (before tax) anywhere on the job side. `tests/test_client_price_only.py`.

## Cooper's part numbers suggest a Pricing Sheet item (1.104.0, the user, Dec 21, 2026: "when generating a quote residental, to make it go quicker ... search online and just search cooper electric with the ai and get a part number and the since we have that part number in our database pull it for a suggested use this item. this shouldnt take much time and or damage really anything")
ONE AI call with web search kept to Cooper Electric's site (`ask_cooper_part_numbers`, `COOPER_PARTS_SCHEMA`, web_search `allowed_domains`
[`COOPER_SITE`]; a model that refuses the filter is asked once more without it; `COOPER_PARTS_TIMEOUT`, no retries) for every unpriced item
at once (`cooper_lookup_items`, at most `COOPER_PARTS_MAX`). It runs only (1) when a residential build ends: `after_caden_build` marks
`CADEN_BEAT.cooper_after` and `_caden_worker` starts it after the build is committed, in its own thread (`start_cooper_parts` →
`look_up_cooper_parts`), or (2) when a person presses **Look up Cooper part numbers** on Needs a price (`quote_cooper_part_numbers`, POST;
GET is the page's cheap "how is it going" while `state` is working). Only part numbers are kept (`Quote.cooper_parts_json`: state, parts by
card key: Cooper's number, the maker's, the product, Cooper's page only (`cooper_url`), a note). The page matches them on the Pricing Sheet
by the indexed part keys each time it opens (`cooper_part_rows`: `PriceItem.part_key`, `SupplierPartNumber.part_key`, two queries), so an
item added later shows up; each match is **Suggested** with Use this (`use_sheet_item`); a number not on the sheet offers Find #… (the
card's search box, which has Search Cooper). Nothing is priced, added or confirmed by the lookup. Tests: `COOPER_PARTS_SYNC` runs it in the
request; other QUOTE_SYNC tests never start it. `tests/test_cooper_part_suggest.py`.

## A quote template is its own quote, edited on Quote templates (1.105.0, the user, Dec 21, 2026: "once a job is saved as a template, in the quote templates page i want to be able to edit the quote without going into that job. it is now a quote template associated with no job")
A template points at its OWN copy of the quote (`template_quote_copy`: settings, options, lines and parts, never the conversation, bid documents,
review or client): `Quote.is_template`, a draft with no maker (`created_by_user_id` None), revision 0, `from_quote_id` and
`QuoteTemplate.source_quote_id` = the job's quote it came from (only read, never changed). `Quote.job_id` is NOT NULL, so the copy keeps the
source's job only as an anchor: every job list leaves it out (`job_detail`'s Quotes and onsite_first `rejectattr('is_template')`, Caleb,
`newest_version`, other drafts, `copy_quote_lookup`; `draft_quote_for` never finds it, having no maker); deleting that job moves the copies to
another job first (`keep_template_quotes`; the only job can't be deleted then). `make_template` copies a new template; saving the same quote again
only renames it (its edits are kept). Templates made before 1.105.0 got their copy once at start (`templates_own_quotes_once`, only the rows
still on a job's quote). **Edit the template** (`quote_template_edit`, `/quotes/templates/<id>/edit`) is Generate quote's page
(`render_quote_builder(job, quote, template=row)`) with nothing of a job: no client, travel, setup popup, kind/count toolbar, commercial
panel, Caden, Confirm & save, repair, AI improvement loop or Start over; the option editors, Needs a price and the autosave work as on a draft.
Their answers come back to it: `template_redirects_back` (after_request) turns a redirect to the anchor job's Generate quote into the template's
page when the address's quote (`quote_of_request`: quote_id, option_id, line_id) is a template copy. A job started from the template gets it
as edited; quotes already made from it don't change. `quote_template_of` matches the source too. `tests/test_quote_template_edit.py`.

## Client-facing wording is never saved over (1.105.1, the user, Dec 21, 2026: "when i add things in the autoquoter manually like a service or an item to an option with client facing wording it isnt adding that to the client facing text for the quote?")
It was added, then lost: live saves take seconds, and a box changed while a line was being added sent a second save from the page as it was
drawn, putting the old bullets back over the wording (and adding the line twice); the option remembered the source, so it never came back.
Now: the option's form posts the bullets as drawn (`bullets_was`, JSON); `posted_bullets` keeps the option's bullets when the box wasn't
changed, and when it was, keeps the office's box plus any line put in since the page was drawn. A new line / part row is emptied as its
save takes it (put back if the save fails), so it is sent once; `keepAndReload` waits for the saves already queued. A Service or item no
longer on the option is forgotten with its lines (`forget_gone_sources`, `wording_source_keys`), so adding it again brings its wording
again; a wording line the office took out stays out only while its source is still on the option. `tests/test_client_wording_kept.py`.

## Remove the ticked materials; the material order keeps its place (1.106.0, the user, Dec 21, 2026: "when ordering materials for a job on the order material screen, when i check off multiple items i should be able to delete them all not just update from cooper. also retain scroll position")
The material order's tick bar (`[data-tick-bar]`, sticky under the top bar so it is in reach anywhere in the list) has **Remove the ticked**
(`data-tick-remove`, a `formaction` on the same form → `remove_job_material_order_items`: every ticked `order_item_id` of this order off at once,
positions renumbered, `material_list_changed`); the page asks first, naming them. The ticks and Remove the ticked are for everyone who may open the
page (as Remove is); Update from Cooper stays admins' only. Every form posted from the page comes back at the same scroll (the page's own script,
sessionStorage `material-order-scroll:<path>`, held against the redirect's `#anchor` jump until the person scrolls). `tests/test_job_materials.py`.

## The generator site visit, and a Service's measurements (1.107.0, the user, Dec 22, 2026: "this is a whole bunch of information to help the onsite checklist if its a generator ... please make sure this is utilized", "mark certain items in a service to say "when i say 100 feet from generator to propane tank this is the part footage that has to be adjusted in this service" ... there could be multiple measurments like that within 1 service ... a statement thats sent to AI when the quote is being made")
**The site visit**: a generator job's questions are four steps (`GENERATOR_STEP_KEYS`): **Why a generator** (why, why Power House, how long it should run
before more propane, `GENERATOR_RUNTIME_TIP`), **The home** (whole or essential circuits and their list, square footage, existing service,
appliances, HVAC with data plates, hot water `GENERATOR_HOT_WATER`, well / sewage / sump `GENERATOR_LOADS`), **Where it goes** (feet to the
house and to the panel `panel_ft`, the clearance table `GENERATOR_CLEARANCES` ticked as checked, notes), **Propane** (`GENERATOR_FUEL`, existing
propane, feet to the tank, crosses a driveway; a new tank: `GENERATOR_TANK_SIZES`, the NFPA 58 placement rules `PROPANE_TANK_RULES` ticked,
`PROPANE_TANK_FACTS` and the supplier's guide `static/docs/propane-250-500-aboveground.pdf`). `generator_answers_from_form` keeps 1.101's keys as
they were and a new answer only when given. `generator_visit_text` says it all to Caden, the job assistant, Observations and the site tip: the
clearances / tank rules NOT confirmed (only once some were ticked), and a new tank's pad, distances and burial. `visit_distances(job)` gives the
measured feet (tank, panel, house) for measurements.
**Measurements**: a Service has `Service.measures_json` (`measures`: [{name, feet}], at most `MEASURES_MAX`, the form's Measurements section,
`measure_name[]` / `measure_feet[]`, saved only with `measures_sent`) and each part `ServiceItem.measure` (its Follows choice, `item_measure[]`;
a form without the section keeps them); `copy_service` copies both. A part's quantity on the Service is for the measurement's feet. On a
quote, `apply_line_measures(line, feet, by)` makes the line's own parts (QuoteLineParts) and sets each following part to the Service's quantity
× feet ÷ the Service's feet, then `reprice_service_line`; the Service never changes. Each line's feet are filled once (`fill_line_measures`,
from `put_options_in_price_order`, kept in `QuoteOptionService.measures_json`: feet, by caden · visit · office · service, done): Caden's feet
(SERVICE_LIBRARY lists `measurements`; his pick's `measurements` in the schema; `MEASUREMENT_RULES` in his prompt only when a Service has one),
else the site visit's by words (`visit_feet_for`, `MEASURE_WORDS_TANK` / `_PANEL` / `_HOUSE`), else the Service's. The Service line's arrow
shows each measurement's feet (`line_measure_rows`, `measure_sent` to `save_line_parts`: a changed one is the office's and is never put back);
Back to the Service's own parts fills them again. No AI call added. `tests/test_generator_visit_measures.py`.

## A built quote is edited, never rebuilt (1.108.0, the user, Dec 27, 2026: "once the quote is made, if i wanna use the ai to say add an emergency disconnect to all the options, it should never rebuild the quote all over again. once the quote is made the only way to rebuild it is to start a new version or start over.")
A message to Caden on a draft that has options goes to `edit_quote_by_message`, never `answer_quote_message`: ONE AI call (`powerhouse_quote_edit`,
`QUOTE_EDIT_SCHEMA`, `QUOTE_EDIT_RULES`, `STEP_TIMEOUTS` 45 s, after a commit) given the job, each option with its line ids, names, quantities and
client lines, and the Services library (`quote_edit_context`), answering with changes (`QUOTE_EDIT_ACTIONS`: add_service · add_part · remove_line ·
set_quantity · add_bullet · remove_bullet, at most `QUOTE_EDIT_MAX`) that `apply_quote_edits` applies on the options named and nothing else: a Service
priced as adding it by hand, a part through `add_manual_line` (the one strong Pricing Sheet match, else Needs a price), never twice on an option;
then `put_options_in_price_order`. The conversation says what changed and what was left alone. Asked to rebuild, Caden changes nothing and says
to start a new version or start over. **Rework** (`rework_quote`) is refused once a quote has options (`REBUILD_ONLY_BY_VERSION`; its button is
gone), and Lighting layout is offered only before the options are built. Only a new version or Start over builds the options again. The
options-apart ask (`OPTIONS_APART_ASK`) is worded as an edit. `tests/test_quote_chat_edits.py`.
**The options the office spells out are built exactly (the user, Dec 27, 2026, after a generator quote came back without the transfer switch and
with its tiers swapped: "fix what you need to so that something like this cant happen")**: Caden's build gets `OFFICE_OPTIONS_RULES` and answers
`office_spelled_options` and, per option, `builds_on` (the option it is "the same as"), `replaced` (what that option has that this one swaps),
`office_items` (every thing the office named for it, with the line covering it) and `extras` (what he added that wasn't named, and why).
`enforce_office_options` (before `order_service_options` and the golden rules) puts back what the option it builds on has (never what was
replaced, never another level of a Service it already has), adds a named thing no line covers (the Service whose name holds its telling words,
`OFFICE_FILLER`, else a part to price) and says both, and the extras, in the conversation. **Nothing reorders or renames the options by
itself**: `put_options_in_price_order(quote, reorder=False)` only fills measurements and wording; the draft warns (`#tier-order`) and Put in
price order (`quote_price_order`) is a person's press; a build reorders only when the office didn't spell the options out. **A built quote's
number of options stays** (`set_quote_option_count` refuses, `set_quote_kind` keeps it; the toolbar shows the count): add, duplicate or remove
options in the editor, or start a new version. `tests/test_office_options.py`.

## The on-site checklist's job search (1.109.0, the user, Dec 30, 2026: "can you make on site checklist page have a search bar")
Sales → Onsite Checklist (`onsite_checklist`) has a search box (`[data-onsite-search]`): typing filters the jobs listed at once in the page
(`data-onsite-text`: number, title, client, company, address; every word must match); Enter (`?q=`) searches every open job in SQL (job number
with or without #, title, job street and town, client's first / last name, company, street), never a completed, declined or archived one,
at most `ONSITE_SEARCH_MAX`. `tests/test_onsite_search.py`.

## Options side by side on Present a quote (1.110.0, the user, Dec 30, 2026, with a comparison-table mockup: "a little switch in the top of present a quote that switched between the current quote view and then this one ... auto catagorize things that we have ... but still keep an option for the current way of seeing quotes")
The presentation's controls have **Options · Side by side** (`?layout=compare`; the pricing and Observations switches keep it). Options is the page
as before and stays the default. Side by side is `_quote_compare.html` from `quote_comparison(quote)`, worked out each time the page opens (nothing
stored, no AI): columns are the options cheapest first, rows are the client line items (bullets and information lines through
`professionalize_scope_bullet`); the same line item is one row of checks; one written a few words differently on some options (`_variant_of`:
at least 2 shared telling words, at most `COMPARE_DIFF_WORDS` different each) is one row labelled with the shared words, each cell that option's
own words (preformed / custom concrete, 1 year / 3 years); an option without it reads Not included; `WARRANTY_LINE` is a row every option has.
Rows go into `COMPARE_GROUPS` by whole words (`compare_group`, tried in `COMPARE_MATCH_ORDER`: warranty and permits before the generator, so a
generator warranty is upkeep), else "Also included". Tapping an option's name highlights its column in the browser only. It stays light in
both looks (`tools/build_modern_css.py` `ALREADY_LIGHT`). `tests/test_quote_compare.py`.

## A recommended number of options in the setup popup (1.111.0, the user, Dec 31, 2026: "when i ask in the beginning of the quote how many options, thats assuming it doesnt have a recommended number based on the description (if i out right say it) or based on the on site checklist. provide a recommended number to select")
The setup popup's How many options opens on `recommended_option_count(job, quote)` and says why ("Recommended: 4 options because …"); the person
can change it, and nothing is decided until Confirm. Rules only, no AI, in order: a count written outright (`STATED_COUNT`: "three options",
"2 choices", digits or `COUNT_WORDS`) in the job's description, then in the site visit's notes; options the description spells out one by one
(`SPELLED_BULLET` ○ sub-bullets, or `SPELLED_NAMED` "Option 1:" / "Option B -"; at least 2); for a residential quote the site visit's ticked
checklist items plus top sellers: the first option, then one more for every `VISIT_STEP_THINGS` (2..6). Nothing to go on: no line, the old
default. Switching to Residential goes back to the recommendation (`data-setup-recommend`), Commercial still suggests 1.
`tests/test_setup_recommend.py`.
