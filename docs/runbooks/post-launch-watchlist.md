# ValuCast Post-Launch Watchlist

Last updated: 2026-06-15

This tracks the remaining operational, model, and product-polish items after ValuCast became the canonical publisher for Dynasty, Prospects, and Buys.

## Operating Rule

Treat the model and pipeline as shipped unless a validator, freshness gate, production check, or repeatable calibration report says otherwise. Do not retune by individual player names.

## Active Watch Items

### Scout switch operator checks

Before activation, record the **currently serving legacy commit and successful Render deploy ID** as a pair. In the ValuCast service's Deploys page confirm Alex can select Rollback for that exact deploy and note the current Auto-Deploy setting. Save its Scout download, all seven dynasty downloads and the Redraft reference. A previous recording can go stale after another deploy. Check the required Ubuntu `pytest` job on the exact release PR head.

**Emergency return to the pre-switch build.** Use the following on Alex's rollback instruction if a failed required check or a busy publisher blocks `python scripts/rollback_scout.py`.

1. In Render's **valucast** service, set Auto-Deploy to Off. Under **Settings → Deploy Hook**, use **Regenerate hook**. Keep the replacement secret private. The daily refresh, roster pulse and manual deploy workflow explicitly call that hook even when automatic deployment is off. Rotation invalidates the URL already held by queued or running jobs. Check Render's Deploys page and cancel any competing deploys already accepted by Render, including queued ones. The next data refresh can still build and push to GitHub.
2. On **Deploys**, select the recorded successful legacy deploy, click **Rollback**, then **Rollback to this deploy**. This reuses the retained build independently of GitHub CI or the GitHub publisher queue. It restores that deploy's code, bundled legacy prices, Scout ranks, history and Redraft data as of that snapshot. Master, private archives and persistent disk data keep their current state. A service restart can briefly interrupt traffic. [Render rollback behavior](https://render.com/docs/rollbacks) · [Deploy hook rotation](https://render.com/docs/deploy-hooks).
3. Verify `/health/ready` reports ready and the recorded commit. Compare the Scout and seven dynasty downloads and Redraft responses against the same deploy's references. A pre-release health response may omit `scout_active`. Check Render's Deploys page again for a competing deploy. If the old artifact has expired, a rebuild of a specific old commit is a different recovery with a new build and new verification; escalate to Alex.
4. On **any switch no-go**, immediately enable the held daily workflow and dispatch it once on master using the morning runbook, even during incident recovery. If already merged, contain deployment hooks as above in parallel. Record the run URL and review the job's commit and hook steps separately. A call to the retired hook can fail after the data commit while the verified legacy build continues serving.
5. Correct the cause of the failed refresh or CI. When publishers have finished, run `python scripts/rollback_scout.py` to merge the legacy selector through the normal protected PR. As soon as GitHub master contains the verified legacy selection, update the repository Actions secret `RENDER_DEPLOY_HOOK_URL` from the new Render hook using the credential UI. If the script already attempted a deploy with the retired hook, retry the command after the attempted job ends. Confirm healthy latest-master legacy serving, then restore the recorded Auto-Deploy setting and check the next refresh and deploy. Keep the emergency build pinned until master is safe to deploy.

**If master moves before the release merge**, stop and record the current PR head and reviewed master SHA. From the clean release branch, fetch and rebase onto the new master:

```sh
git fetch origin master
git rebase origin/master
```

The history file is generated from the **complete committed dated archive**. In a sparse checkout first materialize `data/prediction_archive/valucast_prospect_peak_projection_v1` with `git sparse-checkout add data/prediction_archive/valucast_prospect_peak_projection_v1`. When that generated JSON conflicts, use the already rebased release history builder on the new base. Do not take either JSON side or edit ranks by hand. If the rebase was conflict-free, regenerate it after rebase anyway.

```sh
python scripts/build_prospect_rank_history.py
python -c "import json,pathlib; p=json.loads(pathlib.Path('data/models/valucast_prospect_rank_history.json').read_text(encoding='utf-8')); dates=sorted(f.stem for f in pathlib.Path('data/prediction_archive/valucast_prospect_peak_projection_v1').glob('*.json')); assert dates and p['archive_dates']==dates and p['validation']['ready_for_rank_history']"
git add -- data/models/valucast_prospect_rank_history.json
```

Finish the conflict with `git rebase --continue`, or commit the regenerated file after a conflict-free rebase. Resolve other conflicts explicitly with their owners. In a shell, use the captured full prior PR SHA in `git push --force-with-lease=refs/heads/release/scout-20261208:<prior-PR-SHA> origin HEAD:refs/heads/release/scout-20261208`. Compare `git range-diff <old-master>..<prior-PR-SHA> origin/master..HEAD` and `git diff e589a0bc HEAD`. Send Fable the new SHA, base, full delta and the list of upstream changes separately. Explain any new code changes. Repeat hosted CI, Fable review, and any launch checks or archives whose input hashes changed before asking for the merge.

**First clean-mode refresh failure.** The daily workflow assigns the existing missed-refresh issue to the repository owner on the first failed or cancelled master refresh, including a manual run. Open the linked run to locate the first failed step and check whether the commit reached master. For a carried player-role that disappeared from the legacy price source or a governor hold, retain the last healthy public copy, report the exact ID, format or hold reason to Alex, and inspect the source transaction and governor evidence. Use the normal repair and review process before retrying. Never fill a price by hand or skip validation.

### 1. Watch the next daily pipeline run

Status: active watch

Why it matters: the daily workflow is now responsible for refreshing inputs, building the canonical snapshot, generating Buys, running forward validation, running the quality governor, and publishing the public artifacts.

Evidence to check after the next run:

```bash
python scripts/validate_milb_stat_freshness_audit.py
python scripts/validate_pipeline_observability.py
python scripts/validate_valucast_quality_governor.py
python scripts/validate_front_office_report.py
python scripts/validate_public_data_freshness.py --date YYYY-MM-DD
```

Done when: the scheduled workflow finishes cleanly, generated artifacts are same-day fresh, and production is serving the new snapshot.

### 2. Post-deploy production check

Status: active watch

Check these live surfaces after deploy:

- `/health/ready`
- `/`
- `/?mode=prospects`
- `/?mode=prospects&search=Cooper%20Pratt`
- `/buys`
- `/prospects/share-card?limit=20`
- `/front-office`

Done when: all pages load, the ready endpoint is green, Cooper Pratt and other targeted refresh examples show current stat context, and public "Updated" labels reflect the generated data date.

### 3. Let forward validation mature

Status: time-based watch

Why it matters: forward validation currently tracks movement and retention, not realized MLB outcome accuracy. It is useful, but it needs more days of archived ValuCast ranks before it can support stronger calibration decisions.

Done when: the report has enough dated archives to support bucket-level decisions without leaning on manual player-name reactions.

### 4. Add pitcher targeted refresh support

Status: backlog

Why it matters: hitter call-up cards can now be surgically refreshed without waiting for the next full pipeline. Pitchers need the same workflow for call-ups, injury returns, and stale MiLB lines.

Smallest useful scope:

- Extend `scripts/refresh_milb_player_stats.py` with `--role pitcher`.
- Fetch MLBAM-keyed current MiLB pitching rows.
- Preserve row-level `sample_fetched_date`.
- Validate IP, ERA, WHIP, K, BB, K-BB%, and sample size fields.
- Add pitcher fixtures/tests.
- Update the targeted-refresh runbook.

Done when: a named pitcher can be refreshed by MLBAM ID and the public card reflects the updated current-season line after the snapshot rebuild.

### 5. Review DD audit results

Status: external watch

Why it matters: ValuCast is canonical on its side, but DD can still be an upstream factual-input producer. DD must prove its factual contract is actually factual, not just labeled that way.

Done when: DD findings are either implemented, dismissed with evidence, or converted into a scoped follow-up brief.

### 6. Decide whether to move cron earlier

Status: wait for evidence

Why it matters: moving the schedule earlier only helps if upstream MiLB/Fantrax/public data is already available. If the upstream sources are not ready, an earlier cron only publishes stale or partial data sooner.

Decision rule: use the freshness and pipeline observability artifacts for several runs before changing the schedule.

Done when: evidence shows the upstream data is reliably available earlier than the current run time, or the current schedule is confirmed as the better reliability point.

## Product Polish Queue

These are worth doing, but they are polish and trust work rather than launch blockers.

### A. Player detail card cleanup

Goal: make player cards easier to read and easier to trust on mobile.

Recommended scope:

- Put the current stat strip higher on the card.
- Show the stat season and sample date when available.
- Keep source/freshness language short.
- Reduce repeated label weight so the card feels less dense.
- Keep expanded methodology below the first screen.

### B. Prospect card cleanup

Goal: explain why a prospect is ranked without turning every card into a model essay.

Recommended scope:

- Surface current sample, availability, and source type in one compact row.
- Make history fallback vs current sample obvious.
- Keep category fit separate from universal rank.
- Avoid public-consensus language in the core rank/value area.
- Use detail expansion for uncertainty, not the card header.

### C. Share graphic refinement

Goal: make the public graphics clean enough to share without extra explanation.

Recommended scope:

- Add one short methodology line, such as: `ValuCast ranks combine model projection, current sample, age/level context, availability, and calibration gates.`
- Add a concise freshness/source footer.
- Fix truncation on top-card names where possible.
- Keep Top 20 prospects and Top 40 buys visually consistent.
- Verify mobile screenshot crop and safe area.

### D. Front-office page refinement

Goal: make the readiness grade useful to a non-technical reader.

Recommended scope:

- Lead with grade, release status, and blockers.
- Collapse raw evidence behind sections.
- Show the next evidence target instead of long validator detail.
- Keep the page factual and audit-friendly.

## Not Now

- Do not tune the board by individual names.
- Do not move the daily workflow earlier without observability evidence.
- Do not reintroduce external rankings into ValuCast score generation.
- Do not let DD become the canonical authority for ValuCast public values again.
- Do not make UI polish a reason to reopen the scoring contract unless validators or calibration reports point there.
