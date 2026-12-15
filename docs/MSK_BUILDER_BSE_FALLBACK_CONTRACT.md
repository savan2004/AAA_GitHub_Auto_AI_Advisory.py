# BSE independent financial source — implementation gate

SEBI corporate-filings directory: https://www.sebi.gov.in/curation/corporate_filings.html
Official BSE filing portal: https://www.bseindia.com/corporates/xbrldetails.aspx

BSE integrated financial filings use XBRL/HTML and signed PDFs. The original
filing body and revision listing were not accessible in the 15 December
investigation. Do not guess an endpoint or relabel an NSE filing as BSE.

Admission requires exact exchange-disclosed BSE code/ISIN/symbol mapping,
reporting basis, discrete quarter (not cumulative), INR scale, revenue and
profit definitions, complete revision selection and original bytes SHA-256.
Verify those against independently observed filings and use real-source
acceptance before wiring the adapter into the candidate verifier. A source
hint alone is not evidence. No paid API, alternate-host bypass or arbitrary
URL fetch. Missing or conflicting source data remains WITHHELD.
