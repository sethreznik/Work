# Program Name Generator

A three-word name generator with like/dislike voting. It's served by GitHub Pages at
`/name-generator/` on this repo's site, deployed by `.github/workflows/bird-gallery.yml`.

Until it's connected to a Google Sheet, votes are saved only in each visitor's own browser.

## Connect the Google Sheet (about 5 minutes, once)

1. Create a new Google Sheet, for example "Program name votes".
2. In the Sheet, open **Extensions → Apps Script**.
3. Delete the starter code, paste in everything from `apps-script/Code.gs`, and click **Save**.
4. Click **Deploy → New deployment**. Under "Select type" (the gear icon), choose **Web app**.
   - Execute as: **Me**
   - Who has access: **Anyone**
5. Click **Deploy**, approve the permissions prompt, and copy the **Web app URL** (it ends in `/exec`).
6. Paste that URL into `config.js`:

   ```js
   window.VOTE_API = "https://script.google.com/macros/s/…/exec";
   ```

   Commit the change to `main`. The site redeploys on its own in a minute or two.

The first vote creates two tabs in the Sheet:

- **Votes**: one row per person per name, holding their latest vote (1 = like, -1 = dislike, 0 = removed).
- **Summary**: liked names, most likes first.

If you change `Code.gs` later, use **Deploy → Manage deployments → Edit → New version**, so the URL stays the same.

## Notes

- The page is public. Anyone with the link can vote, and each browser counts as one voter.
- Voters are identified by a random id kept in their browser. No names or emails are collected.
- To reset voting, delete the rows in the Votes tab (keep the header row).
