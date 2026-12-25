V59 | Dhanlaxmi Sales & Collection | Configurable performance | Read START_HERE.txt first

Close the existing app terminal. Extract the ZIP once. The folder containing
START_V59.bat must be named V59 and sit beside test_data_compact and test_data.
Keep the existing data folders in place. Run CHECK_SAVED.bat, then START_V59.bat.
For new data use Admin > Sync Latest Data. Do not start a full sync for notifications.
Tally exports only. Automatic backups stay off. No live data is bundled.
Startup creates local inbox tables and indexes. Targets and grants stay intact.

The bell refreshes on load and each minute while visible. Open Transactions
or Accounting Alert Centre. Read state belongs to the signed-in user.
Admin can see all dealer activity. Managers see events only when authorised
for every involved dealer. Sales staff see only assigned transactions.
Accounts has no inbox access. Delivery and current access are both checked.
Review, interrupted and failed jobs do not publish. A later successful latest
sync releases the queued final revisions. Advanced manual imports are excluded.

Coverage and configuration
Issue Solved clears an accounting alert for everyone at refresh. The
resolution stores only the event ID. No resolver or resolution time is saved.
New V57 alerts compare issue evidence across revisions. Older V55 events
can be cleared individually but lack the new comparison signature.
V57 adds duplicate freight journals with matching invoice and dealer amount,
electronic references shared by receipts and another recognised voucher type,
sale dealer transfers and changes to billed products or quantities.
Combined notes compare dealer, bill set and amount across dates within
April-September or October-March. No descriptive narration is required.
Telangana Karishma 10 kg packet sales at INR 700 and 1050 are exempt
from prevailing price alerts April-September 2026. Return checks remain on.
No separate date-change or backdating alerts. PDF_AUDIT_REVIEW.txt is
historical V55 evidence. V57 rules above take precedence.
* Uses the existing company change boundary, no old notification replay.
  First baseline creation is silent. Previous dealer and amount can come from
  saved identity and revision-matched ageing evidence. Duplicate, bank and
  rate comparisons build up from V54/V55 observations. Missing rates, ambiguous
  references and unobserved old supplies cannot establish a mismatch.
* Possible duplicates are review leads. Compare voucher numbers, same-day
  amounts and lines, and strong bank references. Short cheque numbers alone
  are insufficient. No automatic corrective entries or accounting changes.
* Rate checks use exact Tally stock item (including packing), quoted rate
  unit and first branch below Sundry Debtors as state. Confirm this hierarchy
  and one pack per stock identity. Credit notes without inventory do not
  enter rate checks. Return checks require a single matching bill reference.
* Default billing period is the same day. For verified multi-day periods use
  app/pricing_periods.json, a JSON list of non-overlapping rows like
  [["Gujarat","Example stock 475 g","pkt","20261001","20261231"]]
  Use exact group, stock and rate unit text and inclusive YYYYMMDD dates.
  Example only. No company pricing calendar was supplied. Configuration
  affects future comparisons and does not replay old alerts.
* Confirm custom voucher names, XML rate, bank and bill fields and bounce
  narration on actual Tally output. Unrecognised types may be skipped.
  Cancellation/deletion requires explicit flags. Separated CN discounts,
  unmatched returns and excess quantities are not exception rules.

Earlier V57 verification notes
Includes synthetic and PDF-evidence rule cases, scoped delivery,
read status, session/CSRF checks and export request validation.
Before deployment verify an actual incremental sync, retry without changes,
assignment boundaries, real state pricing, browser layout, load and storage.
Reconcile V53 Updated and V55 offline results, ageing, collection exceptions
and seasonal mapping. Keep local only until deployment security review.
No accounting decisions made for Nirupama, Kartavya, Tukaram or Dhanshri.

