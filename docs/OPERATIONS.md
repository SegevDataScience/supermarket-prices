# Operations

Work in progress: the full runbook (daily run, monitoring, restore, secrets, costs) is written as the VM setup
proceeds. This file names secrets only, never their values.

## Cutover: from the PC to the VM

Do this **only after the VM has completed 2 successful scheduled runs in a row** (check `heartbeat.json` on the
`control` branch of the private data repo: `vm_last_ok` on two consecutive days, and the live page's footer
"מחירים מעודכנים ל-" from a VM build).

1. **Stop the PC publisher.** Disable the Windows scheduled task `SupermarketFamilyPage` (and any other PC schedule),
   so the VM is the only primary publisher:
   `Disable-ScheduledTask -TaskName SupermarketFamilyPage`, then prove it with
   `Get-ScheduledTask -TaskName SupermarketFamilyPage | Select-Object TaskName, State` (State = Disabled).
   `Get-ScheduledTask | Where-Object { $_.Actions.Execute -match 'python|\.bat' }` lists any other schedule to check.
2. **Remove the old publish path.** Delete the public `pages` branch and remove the push trigger and the
   "pages branch" step from `.github/workflows/family-page.yml` (acceptance item L3).
3. **Check the PC.** Run `ops/check_no_local_data.py`; then ask the owner before cleaning the local price cache
   (show the list of folders/files and the total size first; acceptance item L1).

## Carrefour branch-ID table

About half of Carrefour's price files carry an old branch code as `<StoreId>` (the file for branch 402 says 109).
The Stores file shows that code in the branch's name: `... (1090)`.

- `carrefour_ids.json` on the `control` branch of the private data repo maps branch → old code, with the name
  evidence. Edit it in the GitHub web editor: a mapping with `"status": "new"` was accepted by the name rule and
  waits for review; set it to `"reviewed"`, or move the branch to `"blocked"`.
- Every file is checked per day:
  - a1: each branch gets at most one file. Re-issues during the day: the newest wins. Two files at the same time
    for one branch, or one file used for two branches: both rejected.
  - a2: inner ids are reused (117 is branch 117's id and branch 407's old code). Files sharing an inner id are
    compared by content (item code + price rows). If they are 98% or more the same, the old-code file is a copy
    and is rejected; if they are clearly different, both are kept.
- Issues: "Carrefour: new branch-ID mappings to review", "Carrefour: copied or doubled price files".
