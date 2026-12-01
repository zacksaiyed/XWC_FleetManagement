# Cargo Registration invoicing

The Cargo Registration **Create Invoice** action retains the existing row-selection UI. It creates a Draft Sales Invoice from saved Cargo Registration and Cargo Detail values, not the browser's company, customer, price or currency values.

## Per-load POC

Missing optional legacy `allow_bill_on_weight` means per-load billing. Quantity is 1. UOM is the saved billing UOM if present, otherwise the service Item's stock UOM (Transportation Service uses Nos). It never defaults a whole-load charge to kg. Cargo-26-00001 should produce one Transportation Service line at USD 2,080, not 26,000 units at that rate.

Optional legacy weight billing requires an explicit Kg/Kilogram or Tonne/Tonnes unit and derives quantity from the saved Net Weight (kg). Missing/unsupported weight units are rejected rather than guessed. No new billing custom fields or patches are required for this fix.

## Validation and retries

- Saved parent write permission and native Sales Invoice create permissions/validation apply. Guest requests, foreign/duplicate row identities, cancelled registrations, mixed/empty currencies, nonpositive charges and disabled/non-sales/stock Items are rejected.
- The saved parent is loaded with a row lock. Retry of the same already-linked selection returns its valid invoice; mixed invoiced/uninvoiced selections and cancelled/mismatched links require review.
- Parent and line accounting dimensions use the existing Transport Settings mappings.
- Native missing-value/tax/total logic runs and insert does not bypass permissions or mandatory fields. The mapper never submits the invoice or creates GL entries. Invoice insertion and parent link save rely on the request transaction; there are no explicit commits.
- Review company, customer, currency, exchange rate, tax, income/receivable accounts and quantity/UOM on the Draft before submission. A missing site default or currency rate can still require configuration; this patch does not invent an exchange rate.

## Installation

The CargoInvoiceFix bundle is based on 0929df7 and targets xwc/employee-advance-integration. Stop the existing foreground Bench, verify/fetch/fast-forward the bundle, clear elite-poc.localhost cache, then restart the same Bench and hard-refresh the Cargo page. No schema change or migration is required.

On the site, retry Create Invoice once for the saved Cargo-26-00001 row. Keep the generated invoice in Draft for review. The reported KeyError occurred before invoice insertion; do not manually insert a replacement invoice or rerun field-creation patches for it.

## Validation limits

56 isolated tests pass across cargo billing, employee advances and fuel requests (17 cargo cases). Python compilation and diff whitespace checks pass. Tests use Frappe doubles, not MariaDB/Bench. Native invoice insertion, exchange-rate defaults, taxes, permissions, transaction rollback/locking and posting still require site verification. The current live Cargo Registration is Draft; submitted-parent edit constraints remain native Frappe rules. Alternate invoice entry points and broader billing redesign are outside this patch.
