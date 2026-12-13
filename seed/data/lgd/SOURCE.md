# LGD reference data (authoritative State/District list)

- Origin: Local Government Directory (LGD), Government of India, https://lgdirectory.gov.in
- Obtained from the public mirror https://github.com/planemad/india-local-government-directory
  (`administrative/1-state.csv`, `administrative/2-district.csv`), downloaded 2026-12-13.
- The mirror is a dated snapshot: districts created after it was taken are missing.
  Re-download newer files from lgdirectory.gov.in (Download Directory) to refresh.
- This is NOT client data. It is only used to decide which State a client-supplied
  district belongs to. Client spelling is never rewritten to LGD spelling.
