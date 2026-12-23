# Lenses: attacking firmware before shipping

A green replay answers none of these.

- **Unrun CI & wrong job:** Open GitHub run (not badge) — last green? Does `fw.ci_job` target the flashed-binary job (not another workflow/release/laptop)?
- **Masked failures & stale uploads:** Check post-build `tee`, `grep`, `|| true`, trailing `echo done`, or uploading a failed build's leftover file; open files `fw.ci_job` names unread plus skipped actions/Python.
- **Memory map & bootloader:** Source doc for `app_memory_map` (bootloader layout, datasheet, partition table) and who read it? Matches shipped bootloader?
- **OTA slot:** Justify headroom as releases grow into fixed slots; updates never target smallest slot?
- **Wake pin & sleep paths:** Deep-sleep wake pin (ESP32 RTC GPIO, STM32 WKUP)? Test on sleeping board; every sleep path arms wake first?
- **Sleep current:** Left-on peripherals drain a cell in a week (invisible statically) — measure draw (physical claim).
- **RF grant TX & changes:** `ble-tx-power` = grant test-report/manual setting (not listed output)? Can app/HCI/library raise it? Antenna/feed/FEM changed -> measure radiated power (physical claim).
- **Hang & watchdog:** Sealed-device reset path? Unfed or wrong-task-fed watchdog is none.
- **Floating deps:** Ban moving refs (west branch/tag, component ranges, `:stable` images) so builds can't diverge.
