# Stretch quest

An 8-bit stretching and dumbbell coach. It's served by GitHub Pages at `/stretch/` on this
repo's site, deployed by `.github/workflows/bird-gallery.yml`.

The page is public (but not indexed or linked). History is kept in each visitor's own browser.
Lifts can also be copied to the "Lifts" tab of a private Google Sheet, and weigh-ins to its weight tab for that year, for whoever has the key.
A weigh-in adds the next row with the usual formulas, or fills in that day's row. It never replaces a weight without asking.
Weight tabs are found by id (`WEIGHT_TABS` in `Code.gs`), so they can be renamed; their first five headings must stay. Each covers dates from its `from` date on.

## Connect the Google Sheet (once)

1. Open the Sheet, then **Extensions → Apps Script**. Replace the starter code with `apps-script/Code.gs`.
2. On the `KEY` line, type a private key of 12 or more characters between the quotes. Save. Don't commit it.
3. **Deploy → New deployment → Web app**. Execute as: **Me**. Who has access: **Anyone**.
4. Approve the permissions prompt and copy the Web app URL (it ends in `/exec`).
5. Paste the URL into `config.js` and commit to `main`.
6. On each device, open the page, go to **Your progress → Google Sheet**, and enter the key.

If you change `Code.gs` later, use **Deploy → Manage deployments → Edit → New version**, so the URL stays the same.
Saving alone doesn't update it. To check, open the `/exec` URL in a browser: it should show the same `version` as `Code.gs`.
Keep the Lifts headings and ID column: the ID stops a set being added twice.
