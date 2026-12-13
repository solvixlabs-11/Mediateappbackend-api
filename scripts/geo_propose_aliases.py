"""Build the PROPOSED client-district -> LGD-district alias table for human review.

Nothing here is imported. The importer only reads rows a reviewer marks approved=YES in
seed/data/client_geo/district_alias_approved.csv (a separate file created by the reviewer).

basis: SPELLING = client spelling/old name of that same district; PLACE = client wrote a town
that sits in the proposed district (inferred geography, needs a local check).
"""
import csv
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from import_geography import SRC, load_lgd, load_rows, norm, resolve_pairs  # noqa: E402

S, P = "SPELLING", "PLACE"
G, OD_, U, C, J, M = "GUJARAT", "ODISHA", "UTTAR PRADESH", "CHHATTISGARH", "JHARKHAND", "MAHARASHTRA"
# client district -> (state, LGD district, basis, note)
PROPOSALS = {
    "KHURDA": (OD_, "KHORDHA", S, ""), "BALASORE": (OD_, "BALESHWAR", S, ""),
    "AHMEDABAD": (G, "AHMADABAD", S, ""), "AHEMDABAD": (G, "AHMADABAD", S, ""),
    "AHEMADABAD": (G, "AHMADABAD", S, ""), "AHEMDABADA": (G, "AHMADABAD", S, ""),
    "SUNDERGARH": (OD_, "SUNDARGARH", S, ""), "AZAMGRH": (U, "AZAMGARH", S, ""),
    "PANCHMAHAL": (G, "PANCH MAHALS", S, ""), "KUTCH": (G, "KACHCHH", S, ""),
    "SARGUJA": (C, "SURGUJA", S, ""), "MEHSANA": (G, "MAHESANA", S, ""), "MEHSANAS": (G, "MAHESANA", S, ""),
    "SABARKANTHA": (G, "SABAR KANTHA", S, ""), "BANASKANTHA": (G, "BANAS KANTHA", S, ""),
    "CHOTAUDEPUR": (G, "CHHOTAUDEPUR", S, ""), "KEONJHAR": (OD_, "KENDUJHAR", S, ""),
    "JAGATSINGHPUR": (OD_, "JAGATSINGHAPUR", S, ""), "KENDRAPADA": (OD_, "KENDRAPARA", S, ""),
    "GAZIYABAD": (U, "GHAZIABAD", S, ""), "BALODABAZAR": (C, "BALODA BAZAR", S, ""),
    "BELGAON": ("KARNATAKA", "BELAGAVI", S, "Belgaum, renamed Belagavi"),
    "KAWARDHA": (C, "KABIRDHAM", S, "Kawardha is the HQ of Kabirdham"), "KORIYA": (C, "KOREA", S, ""),
    "SANT RAVIDASNAGAR": (U, "BHADOHI", S, "Sant Ravidas Nagar = Bhadohi"),
    "ALLAHABAD": (U, "PRAYAGRAJ", S, "renamed 2018"), "DHARASHIV": (M, "OSMANABAD", S, "renamed Dharashiv 2023; snapshot has old name"),
    "SIDHUDURG": (M, "SINDHUDURG", S, ""), "MAHRAJGANJ": (U, "MAHARAJGANJ", S, ""), "VALSA": (G, "VALSAD", S, ""),
    "TAPIE": (G, "TAPI", S, "cities VYARA/VYARAE are in Tapi"), "FAIZABAD": (U, "AYODHYA", S, "renamed 2018"),
    "MANENDRAGARH": (C, "MANENDRAGARH CHIRIMIRI BHARATPUR", S, ""),
    "CHAMPA": (C, "JANJGIR-CHAMPA", S, "Champa is a town in Janjgir-Champa"),
    "RAN CHI": (J, "RANCHI", S, "typo"),
    "BHUBNESHWAR": (OD_, "KHORDHA", P, "Bhubaneswar is in Khordha"), "BHUBANESWAR": (OD_, "KHORDHA", P, "Bhubaneswar is in Khordha"),
    "JAMSHEDPUR": (J, "EAST SINGHBHUM", P, ""), "KANPUR": (U, "KANPUR NAGAR", P, "Kanpur Dehat also exists; city KANNAUJ listed under KANPUR needs a check"),
    "PALANPUR": (G, "BANAS KANTHA", P, ""), "DEESA": (G, "BANAS KANTHA", P, ""), "THARAD": (G, "BANAS KANTHA", P, ""),
    "BARDOLI": (G, "SURAT", P, "also holds non-geographic city values (hospital/road names)"),
    "ROURKELA": (OD_, "SUNDARGARH", P, ""), "BERHAMPUR": (OD_, "GANJAM", P, ""), "JEYPORE": (OD_, "KORAPUT", P, ""),
    "JETPUR": (G, "RAJKOT", P, ""), "DHORAJI": (G, "RAJKOT", P, ""), "AMBIKAPUR": (C, "SURGUJA", P, ""),
    "SILVASA": ("THE DADRA AND NAGAR HAVELI AND DAMAN AND DIU", "DADRA AND NAGAR HAVELI", P, "UT name in LGD snapshot may differ"),
    "SILVASSA": ("THE DADRA AND NAGAR HAVELI AND DAMAN AND DIU", "DADRA AND NAGAR HAVELI", P, "client spelling variant"),
    "VERAVAL": (G, "GIR SOMNATH", P, ""), "KODINAR": (G, "GIR SOMNATH", P, ""), "KESHOD": (G, "JUNAGADH", P, ""),
    "SIDHPUR": (G, "PATAN", P, ""), "BHILAI": (C, "DURG", P, ""), "HIMMATNAGAR": (G, "SABAR KANTHA", P, ""),
    "DONGARGARDH": (C, "RAJNANDGAON", P, ""), "BHAWANIPATNA": (OD_, "KALAHANDI", P, ""),
    "JAGDALPUR": (C, "BASTAR", P, ""), "DALTONGANJ": (J, "PALAMU", P, ""), "BURLA": (OD_, "SAMBALPUR", P, ""),
    "TALCHER": (OD_, "ANUGUL", P, ""), "TITILAGARH": (OD_, "BALANGIR", P, ""), "PATNAGARH": (OD_, "BALANGIR", P, ""),
    "KANTABANJI": (OD_, "BALANGIR", P, ""), "RAJKHARIAR": (OD_, "NUAPADA", P, ""),
    "ICHALKARANJI": (M, "KOLHAPUR", P, ""), "KAGAL": (M, "KOLHAPUR", P, ""),
    "SAWANTWADI": (M, "SINDHUDURG", P, ""), "KUDAL": (M, "SINDHUDURG", P, ""),
    "NADIAD": (G, "KHEDA", P, ""), "NADIYAD": (G, "KHEDA", P, ""), "NOIDA": (U, "GAUTAM BUDDHA NAGAR", P, ""),
    "VASCO": ("GOA", "SOUTH GOA", P, ""), "ANKHLESHWAR": (G, "BHARUCH", P, ""),
    "KASHIPUR": ("UTTARAKHAND", "UDHAM SINGH NAGAR", P, ""), "GOPIGANJ": (U, "BHADOHI", P, ""),
    "GYANPUR": (U, "BHADOHI", P, ""), "HANDIA": (U, "PRAYAGRAJ", P, ""), "DHROL": (G, "JAMNAGAR", P, ""),
    "MODASA": (G, "ARAVALLI", P, ""),
}
# Deliberately NOT proposed (need the client): BILASPUR (CG vs HP), BALRAMPUR (CG vs UP), GOA (North/South),
# GUJARAT (a State name), AKBARPUR/HASANPUR (several States), compound city values, garbled strings.


def main():
    lgd_states, by_district = load_lgd()
    unresolved = [p for p in resolve_pairs(load_rows(), lgd_states, by_district, {}).values() if not p["resolved"]]
    agg = defaultdict(lambda: {"rows": 0, "cities": set()})
    for u in unresolved:
        agg[u["district"]]["rows"] += u["occurrences"]
        agg[u["district"]]["cities"].add(u["city"])
    out = SRC / "district_alias_proposed.csv"
    if out.exists():
        sys.exit(f"{out} already holds reviewed approvals; refusing to overwrite it.")
    n_prop = 0
    with open(out, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["client_district", "source_rows", "example_cities", "proposed_state", "proposed_lgd_district",
                    "lgd_code", "basis", "lgd_check", "note", "approved"])
        for d, a in sorted(agg.items(), key=lambda kv: -kv[1]["rows"]):
            p = PROPOSALS.get(d)
            ex = "; ".join(sorted(a["cities"])[:4])
            if not p:
                w.writerow([d, a["rows"], ex, "", "", "", "NO_PROPOSAL", "", "needs client input", ""])
                continue
            st, name, basis, note = p
            hit = [x for x in by_district.get(norm(name), []) if x["state"] == st]
            check = "target found in LGD" if hit else "TARGET NOT IN LGD SNAPSHOT"
            n_prop += bool(hit)
            w.writerow([d, a["rows"], ex, st, name, hit[0]["district_code"] if hit else "", basis, check, note, ""])
    print(f"proposed with LGD-verified target: {n_prop}; total client districts reviewed: {len(agg)} -> {out}")


if __name__ == "__main__":
    main()
