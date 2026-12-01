# Trip fuel company and currency correction

## Problem and behaviour

A Tanzania Trip could create a Fuel Request for the user's default parent
company, while its fuel row inherited ZMW. New fuel rows now use the Trip
company's currency, and new Fuel Request headers explicitly use its company,
truck and assigned driver. Existing saved prices are not silently converted.

Approval and purchase require the saved header and fuel row to match the Trip
company/currency. Approval records the authenticated actor and updates the
header before the UI reloads. Fuel approvals require native Fuel Requests write
permission (System Manager in the shipped permission table), and Trip write
permission. Guest processing is disabled for these decision methods.

The existing Create Purchase Order UI accepts only Trip and row identities
from its browser payload. It reloads and locks the persisted records, uses the
approved saved supplier/quantity/rate, and reuses the linked PO on retry. Native
PO insert permissions and validation apply. It creates a Draft, never submits.
Stock items require a Truck Fuel Warehouse belonging to the Trip company;
non-stock items can follow a direct supplier purchase without a warehouse.
The erroneous assignment of a Supplier name to PO.department was removed.

This workflow currently supports company-currency, In House, draft Trips.
FX and return-route fuel requests need a separately reviewed workflow.
It does not change unrelated stock, journal, advance or claim records.

## Install

Import the Git bundle on xwc/employee-advance-integration and fast-forward from
419a523. Stop the existing foreground Bench before switching source. No schema
changes are included, so a migration is not required for this commit. Clear the
site cache, restart the existing Bench, then hard-refresh the browser.

## Explicit correction of the pending POC request

Read-only checks on 1 December 2026 found:

- TRIP-0001 belongs to Elite Transport Private LTD (Tanzania).
- REQF001: Elite Trans Logistics Limited / Waiting Approval.
- hf826jpcpl: DEMO-DIESEL, 800 litres, ZMW, rate 3000, total 2400000,
  Requested, purchase_order null.
- The POC rate was explicitly intended as **TZS 3000**, not ZMW 3000. This
  correction relabels that mistaken test input; it is not an FX conversion.

After installing and restarting, run on the Mac from elite-transport-poc:

```bash
docker exec \
  -w /workspace/development/frappe-bench \
  elite-poc-frappe-1 bench --site elite-poc.localhost execute \
  vsd_fleet_ms.fuel_requests.repair_pending_request \
  --kwargs '{"fuel_request_name":"REQF001","trip_name":"TRIP-0001","row_name":"hf826jpcpl","expected_company":"Elite Trans Logistics Limited","expected_currency":"ZMW","currency":"TZS","expected_quantity":800,"expected_rate":3000}'
```

The helper requires System Manager and native write permissions. It locks the
Trip/header/row, checks the exact identities, old company/currency/quantity/rate,
exactly one row, Waiting Approval / Requested, no approval or receipt evidence,
and no linked PO. On mismatch it raises before writing. It adds a Trip comment
and changes only the pending header company and the row currency/derived total.
There are no explicit commits: Bench commits success; failure must roll back.
Expected result: Tanzania company, TZS, 800 x 3000 = 2400000, ledger_changed false.
Repeating the correction after success is deliberately refused by the old-value
checks. Do not alter the expected values merely to bypass a refusal.

## Site verification still required

1. Query REQF001 company and hf826jpcpl currency/rate/total again.
2. Refresh both forms; the Trip row must show TZS, not ZK.
3. Approve the selected row in REQF001. Verify Approved and Fully Processed.
4. Use the Trip row's Create Purchase Order. Check the Draft's Tanzania company,
   supplier Puma Energy Tanzania, currency TZS, DEMO-DIESEL, quantity 800,
   rate 3000 and untaxed total 2400000. Review tax/account defaults separately.
5. Retry PO creation; it must reuse the same linked document.
6. Complete native purchase/invoice/payment as a separate reviewed POC step.
   A PO is not an expense posting or proof that stock was received or consumed.
7. A stock scenario requires a stock item, warehouse, receipt and issue. The
   current DEMO-DIESEL was configured non-stock; don't click Reduce Stock for it.

## Validation

`python -m unittest discover -s tests -p 'test_*_unit.py' -v` runs isolated service
tests, including default-company/currency mismatch, guarded correction refusal,
permissions, decision status, persisted PO mapping and duplicate retry. These
use a test double, not a live Frappe/MariaDB site. Native PO validation, live
locking/concurrency, multiple roles and the browser flow remain site checks.
