# December 2026 — Page 04 visual QA correction

Run: 2026-12-07 (Asia/Kolkata)
Page: 04 / 16 — Global & Indian Economy
Status: CONTENT_DRAFT_WITHHELD; NOT DESIGN-3-CERTIFIED; NOT ASSEMBLY-ELIGIBLE

## Defect found during visual inspection
The 6 Dec standalone PDF used plain table strings in a fixed-width table. The interpretation column overflowed/clipped horizontally on the GDP and sectoral GVA rows.

## Correction
- Converted table cells to wrapped ReportLab Paragraphs.
- Rebalanced the A4 table columns to 34 mm / 57 mm / 81 mm.
- Reduced table cell typography to 6.7 pt with 8.6 pt leading.
- Simplified the GDP comparison wording without changing the reported values.
- Re-rendered the PDF and visually inspected the full page at 120 dpi.

## QA result
- Page count: 1.
- Table row text now wraps inside all three columns; no horizontal clipping observed.
- Chart labels and values remain inside the chart region.
- Footer and source list remain inside page margins.
- This verifies only the standalone content draft layout, not parity with the locked Design 3 interior template.

## Artifact
- File: `MSK_2026-12_Page04_Global_Indian_Economy_DRAFT_07Dec_QA.pdf`
- Size: 5,426 bytes.
- SHA-256: `7f1dac971e25ad2497a8dfeaf301edc976edc9e1796271dd64c8f2dda5778d8f`
- Rendered preview: current conversation artifact `preview.png`; not committed to repository.
- PDF binary: current conversation artifact only; not committed to repository.

## Financial/source gates
Three official MoSPI releases are cited in the PDF (Q2 FY27 GDP, October 2026 IIP quick estimate, October 2026 CPI provisional). Their original PDF bytes were not retrieved for local byte-level hashing in this run. The MSK-5 approved handoff, source authenticity, independent reviewer, and Design 3 asset-parity flags remain false. This page remains WITHHELD from the 16-page assembly.

No market target, stock recommendation, trading signal, Telegram send, archive release, owner approval, merge or deployment is claimed.
