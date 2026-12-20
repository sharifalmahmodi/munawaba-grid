"""Fetch NASA POWER hourly irradiance + temperature for Arab cities (free, no key)."""
import json, os, sys, urllib.request
CITIES = {"sanaa": (15.37, 44.19), "aden": (12.78, 45.03), "taiz": (13.58, 44.02),
          "beirut": (33.89, 35.50), "baghdad": (33.31, 44.36), "gaza": (31.50, 34.47)}
def fetch(city, year, outdir="data"):
    lat, lon = CITIES[city]; os.makedirs(outdir, exist_ok=True)
    url = ("https://power.larc.nasa.gov/api/temporal/hourly/point"
           f"?parameters=ALLSKY_SFC_SW_DWN,T2M&community=RE&longitude={lon}&latitude={lat}"
           f"&start={year}0101&end={year}1231&format=JSON&time-standard=LST")
    with urllib.request.urlopen(url, timeout=180) as r:
        data = json.load(r)
    path = os.path.join(outdir, f"{city}-{year}.json")
    json.dump(data, open(path, "w")); return path
if __name__ == "__main__":
    for city in CITIES:
        for year in (2023, 2024):
            print(fetch(city, year, sys.argv[1] if len(sys.argv) > 1 else "data"))
