# Scout organization artwork

The generator uses these local assets for 1080 × 1350 Top 10 exports. It makes no network requests.

* Each club code in `web.mlb_images.TEAM_NAMES` has a 1080 × 279 PNG from the approved second layout. The header combines original city artwork, ValuCast branding and the club mark. The year and guide label are drawn at render time.
* The shared 1080 × 1071 `list.png` supplies column headings, blank badges, rules and the background. Keep ten 91-pixel rows below the 54-pixel column header. The renderer supplies all player information, numbers and footer text.
* Club marks come from MLB's [team-cap-on-dark collection](https://www.mlbstatic.com/team-logos/team-cap-on-dark/111.svg) by MLB team ID and belong to their respective owners.
* `profile_positions.json` contains display fallbacks from [MLB player profiles](https://statsapi.mlb.com/api/v1/people/701388) checked December 15, 2026. Keys are MLBAM IDs. Use the release record first. Update only from verified throwing hands and primary positions. An unknown throwing hand leaves a generic pitcher label.
* Rank numerals use Anton under the adjacent SIL Open Font License. The other dynamic text uses the existing Archivo files in `static/fonts`.

To check a change, open `/prospects/share-card?org=MIA&limit=10` and its PNG and SVG equivalents. Verify that adding an extra filter returns the ordinary filtered export.
