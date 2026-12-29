import hashlib
import json
import os

import requests
import mercantile
from pyproj import Transformer

from components_monitoring import monitor_components

DATASET_PATH = "lidar/instatus-lidar-datatest.json"

LIDAR_BASE_URL = "https://api.stac.teledetection.fr/collections/lidarhd/items"
LIDAR_SCRAPING_BASE_URL = os.environ.get("LIDAR_SCRAPING_URL")
LIDAR_FALLBACK_BASE_URL = "https://data.geopf.fr/wfs/ows"


def monitor_suisse_lidar(x, y, z):
    STAC_URL = "https://data.geo.admin.ch/api/stac/v1/search"
    COLLECTION = "ch.swisstopo.swisssurface3d"

    print("Retrieve lidar download url on SUISSE URL ...")
    try:
        tile = [x, y, z]
        bbox = mercantile.bounds(*tile)
        minx, miny = bbox[0], bbox[1]
        maxx, maxy = bbox[2], bbox[3]

        parameters = {
            "collections": COLLECTION,
            "intersects": json.dumps(build_geojson_polygon(minx, miny, maxx, maxy))
        }

        print(build_geojson_polygon(minx, miny, maxx, maxy))
        response = requests.get(STAC_URL, params=parameters, timeout=30)
        response.raise_for_status()
        data = response.json()

        if "features" not in data:
            return None

        for feature in data["features"]:
            assets = feature.get("assets", {})
            for key, value in assets.items():
                if key.endswith(".copc.laz"):
                    href = value.get("href")
                    if href:
                        print(href)
                        return href

    except Exception as e:
        print(e)

def build_geojson_polygon(minx, miny, maxx, maxy):
    return {
        "type": "Polygon",
        "coordinates": [[
            [minx, miny],
            [maxx, miny],
            [maxx, maxy],
            [minx, maxy],
            [minx, miny],
        ]]
    }

def get_principal_lidar_url(x, y, z):
    print("Retrieve lidar download url on principal URL ...")
    try:
        tile = [x, y, z]
        bbox = mercantile.bounds(*tile)
        minx, miny = bbox[0], bbox[1]
        maxx, maxy = bbox[2], bbox[3]
        params = {"bbox": f"{minx},{miny},{maxx},{maxy}"}

        print("Calling:", LIDAR_BASE_URL)
        response = requests.get(LIDAR_BASE_URL, params=params, timeout=10)
        print("HTTP Status:", response.status_code)
        response.raise_for_status()
        data = response.json()

        if "features" in data and len(data["features"]) > 0:
            href = data["features"][0]["assets"]["data"]["href"]
            print(f"LIDAR-IGN={href}")
            return href

    except requests.exceptions.RequestException as e:
        print("Principal URL failed:", type(e).__name__, e)

    return None

def monitor_lidar(x, y, z, is_downloadable):
    """
    Try each lidar URL source in order (principal, scraping, IGN WFS fallback)
    until one yields a URL that is actually downloadable. A source that
    returns a URL but fails to download also triggers the next fallback.
    """
    sources = [
        ("principal", lambda: get_principal_lidar_url(x, y, z)),
        ("scraping", lambda: scrape_lidar_bbox(x, y, z)),
        ("ign fallback", lambda: retrieve_ign_lidar_from(x, y, z)),
    ]

    last_url = None

    for name, get_url in sources:
        url = get_url()
        last_url = url or last_url

        if not url:
            print(f"Lidar not found on {name} url, process next fallback")
            continue

        if is_downloadable(url):
            return url, True

        print(f"Lidar url from {name} source is not downloadable, process next fallback")

    return last_url, False

def scrape_lidar_bbox(x, y, z):
    print("Retrieve lidar download url on scraping URL ...")
    try:
        tile = [x, y, z]
        bbox = mercantile.bounds(*tile)
        minx, miny = bbox[0], bbox[1]
        maxx, maxy = bbox[2], bbox[3]
        params = {"bbox": f"{minx},{miny},{maxx},{maxy}"}

        print("Calling:", LIDAR_SCRAPING_BASE_URL)
        response = requests.get(LIDAR_SCRAPING_BASE_URL, params=params, timeout=10)
        print("HTTP Status:", response.status_code)
        response.raise_for_status()
        data = response.json()

        tiles = data.get("tiles", [])
        if tiles:
            href = tiles[0]["url"]
            print(f"LIDAR-SCRAPING={href}")
            return href

    except requests.exceptions.RequestException as e:
        print("Scraping URL failed:", type(e).__name__, e)

    return None

def retrieve_ign_lidar_from(x, y, z):
    transformer = Transformer.from_crs("EPSG:4326", "EPSG:2154", always_xy=True)
    tile = [x, y, z]

    bbox = mercantile.bounds(*tile)
    minlon, minlat = bbox.west, bbox.south
    maxlon, maxlat = bbox.east, bbox.north

    # Conversion to Lambert 93
    minx, miny = transformer.transform(minlon, minlat)
    maxx, maxy = transformer.transform(maxlon, maxlat)

    params = {
        "service": "WFS",
        "version": "2.0.0",
        "request": "GetFeature",
        "typeNames": "IGNF_LIDAR-HD_METADONNEE:metadata",
        "srsName": "EPSG:2154",
        "outputFormat": "application/json",
        "bbox": f"{minx},{miny},{maxx},{maxy},EPSG:2154"
    }

    try:
        response = requests.get(LIDAR_FALLBACK_BASE_URL, params=params, timeout=10)
        print(f"Fallback ign request url={response.url}")
        response.raise_for_status()
        ign_feature_collection = response.json()
    except requests.exceptions.RequestException as e:
        print("Fallback ign request failed:", type(e).__name__, e)
        return None
    except requests.exceptions.JSONDecodeError as e:
        print("Fallback ign response was not valid JSON:", e)
        return None

    features = ign_feature_collection.get("features", [])
    print(f"Fallback ign FeatureCollection={ign_feature_collection}")
    if features:
        lidar_url = features[0].get("properties", {}).get("url_npl")
        print(f"LIDAR FALLBACK URL={lidar_url}")
        return lidar_url
    return None

def download_first_mb(url, max_bytes=1024*1024, timeout=120):
    if url is None:
        return False
    try:
        with requests.get(url, stream=True, timeout=timeout) as r:
            r.raise_for_status()
            downloaded = 0
            for chunk in r.iter_content(chunk_size=8192):
                downloaded += len(chunk)
                if downloaded >= max_bytes:
                    break
        return downloaded > 0
    except requests.RequestException as e:
        print(f"Error while downloading lidar file : {str(e)}")
        return False


def check_lidar_hash_validity(url, lidar_hash_ref):
    if not url:
        print("No LIDAR URL found.")
        return False

    h = hashlib.sha256()

    print(f"Download for hash checking on : {url}")

    try:
        with requests.get(url, stream=True, timeout=120) as response:
            response.raise_for_status()

            for chunk in response.iter_content(chunk_size=1024 * 1024):
                if chunk:
                    h.update(chunk)

    except requests.RequestException as e:
        print(f"Unable to download lidar: {e}")
        return False

    calculated_hash = h.hexdigest()

    print(f"Expected hash = {lidar_hash_ref}")
    print(f"Actual hash = {calculated_hash}")

    return calculated_hash == lidar_hash_ref

def find_lidar_error(address):
    x, y, z = map(int, address["xyz"].split(","))
    lidar_hash = address.get("lidarHash")
    is_downloadable = (lambda u: check_lidar_hash_validity(u, lidar_hash)) if lidar_hash else download_first_mb

    if address["layer"] == "SUISSE":
        url = monitor_suisse_lidar(x, y, z)
        found = is_downloadable(url)
    else:
        url, found = monitor_lidar(x, y, z, is_downloadable)
    if found:
        return None
    return f"LiDAR non telechargeable ou modifie ({url})" if url else "aucun LiDAR trouve"


def lidar_texts(address):
    name = address["address"]
    return f"Lidar unavailable on address {name}", "Lidar link is not available", f"Lidar available on address={name}"


if __name__ == '__main__':
    monitor_components("LiDAR HD", DATASET_PATH, "INSTATUS_PAGE_ID", find_lidar_error, lidar_texts)
