"""
Monitoring de l'etat du geoserver (recuperation d'images) sur Instatus.

Remplace le workflow Tile19-instatus : memes tuiles et meme seuil, mais les images sont demandees directement
au geoserver (WMS GetMap, meme requete que geodata) au lieu de passer par la lambda tile19.

Une tuile est KO si le geoserver ne repond pas, ne renvoie pas une image, ou renvoie une image blanche/noire
ou contenant un message d'erreur (memes controles que les monitorings HD et LD).

Un seul composant Instatus pour le serveur (GEOSERVER_COMPONENT_ID) :
  au moins FAILURE_THRESHOLD tuiles KO -> cree un incident avec le template INSTATUS_UNAVAILABLE_IMAGE_TEMPLATE_ID
  moins de FAILURE_THRESHOLD tuiles KO -> resout l'incident ouvert avec INSTATUS_AVAILABLE_IMAGE_TEMPLATE_ID
Titre, message et statut du composant viennent des templates Instatus. Le template d'indisponibilite doit etre lie au
composant : c'est par lui que l'incident ouvert est retrouve au controle suivant.
Une couche isolee en panne ne declenche donc rien ici : c'est le role des monitorings HD et LD.

Usage :
  python geoserver/instatus_geoserver_monitoring.py
  python geoserver/instatus_geoserver_monitoring.py --dry-run   # sans Instatus
"""
import argparse
import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import cv2
import numpy as np
import requests

from geoserver.is_image_corrupted import image_contains_failed_text, is_img_blank_or_black
from threed.instatus_3d_monitoring import (
    EARTH_CIRCUMFERENCE, INSTATUS_BASE_URL_V1, INSTATUS_BASE_URL_V2, build_session, fetch_active_incidents,
    fetch_components_statuses, log,
)

NAME = "Geoserver"
GEOSERVER_WMS_URL = os.environ.get("GEOSERVER_WMS_URL") or "http://35.181.83.111/geoserver/cite/wms"
DATASET_PATH = "geoserver/instatus-geoserver-datatest.json"
FAILURE_THRESHOLD = 20
TILE_SIZE_PX = 1024
CONNECT_TIMEOUT_S, READ_TIMEOUT_S = 10, 60
# Decalage de la bbox hors de la grille XYZ, comme dans geodata (AreaPictureMapLayerAvailabilityChecker) : une bbox
# alignee peut etre servie par le cache de tuiles (GeoWebCache) alors que la source est en panne.
GRID_MISALIGNMENT_RATIO = 0.1


def off_grid_bbox(x, y, z):
    """Emprise EPSG:3857 (minx, miny, maxx, maxy) de la tuile, decalee hors de la grille."""
    size = EARTH_CIRCUMFERENCE / 2 ** z
    minx = (x + GRID_MISALIGNMENT_RATIO) * size - EARTH_CIRCUMFERENCE / 2
    miny = EARTH_CIRCUMFERENCE / 2 - (y + 1 - GRID_MISALIGNMENT_RATIO) * size
    return minx, miny, minx + size, miny + size


def find_tile_error(tile):
    """Raison de l'echec de la tuile, None si l'image est correcte."""
    params = {
        "layers": tile["layer"], "format": "image/jpeg", "width": TILE_SIZE_PX, "height": TILE_SIZE_PX,
        "bbox": ",".join(repr(v) for v in off_grid_bbox(tile["x"], tile["y"], tile["z"])),
        "srs": "EPSG:3857", "transparent": "true", "service": "WMS", "request": "GetMap", "version": "1.3.0",
    }
    try:
        response = requests.get(GEOSERVER_WMS_URL, params=params, timeout=(CONNECT_TIMEOUT_S, READ_TIMEOUT_S))
    except requests.exceptions.RequestException as e:
        return f"geoserver injoignable ({type(e).__name__})"
    if response.status_code != 200:
        return f"HTTP {response.status_code}"
    # le geoserver renvoie ses erreurs WMS en XML avec un statut 200
    if not response.headers.get("Content-Type", "").startswith("image"):
        text = re.sub(r"<[^>]*>", " ", response.text)
        return f"erreur WMS : {' '.join(text.split())[:300]}"
    if not response.content:
        return "image vide"
    image = cv2.imdecode(np.frombuffer(response.content, dtype=np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        return "image illisible"
    if is_img_blank_or_black(image):
        return "image blanche ou noire"
    if image_contains_failed_text(image):
        return "image contenant un message d'erreur"
    return None


def check_tile(tile):
    start = time.time()
    error = find_tile_error(tile)
    log(tile["layer"], f"{tile['z']}/{tile['x']}/{tile['y']} {'KO : ' + error if error else 'OK'} "
                       f"({time.time() - start:.1f}s)")
    return error


def update_instatus_from_templates(session, page_id, component_id, is_down, incident_id):
    if is_down and incident_id:
        print(f"[SKIP] incident {incident_id} already open")
    elif is_down:
        template_id = os.environ["INSTATUS_UNAVAILABLE_IMAGE_TEMPLATE_ID"]
        response = session.post(f"{INSTATUS_BASE_URL_V1}/{page_id}/incidents/{template_id}", json={})
        response.raise_for_status()
        incident_id = response.json()["id"]
        print(f"[CREATE] incident {incident_id}")
        if fetch_active_incidents(session, page_id).get(component_id) != incident_id:
            sys.exit(f"Incident {incident_id} is not linked to component {component_id} : it would never be resolved, "
                     f"check the components of template {template_id}")
    elif incident_id:
        template_id = os.environ["INSTATUS_AVAILABLE_IMAGE_TEMPLATE_ID"]
        session.post(f"{INSTATUS_BASE_URL_V2}/{page_id}/incidents/{incident_id}/incident-updates/{template_id}",
                     json={}).raise_for_status()
        print(f"[RESOLVE] incident {incident_id}")
    else:
        print("No action required, monitoring OK, no open incident.")


def write_step_summary(tiles, errors, status, message):
    """Tableau des tuiles dans le resume du job GitHub Actions (sans effet en local)."""
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not summary_path:
        return
    lines = [f"## {NAME} : {status}", "", message, "", "| Couche | Position | Resultat |", "|---|---|---|"]
    for tile, error in zip(tiles, errors):
        result = (error or "OK").replace("|", "\\|")
        lines.append(f"| {tile['layer']} | {tile['latitude']:.5f}, {tile['longitude']:.5f} | {result} |")
    with open(summary_path, "a", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def instatus_geoserver_monitoring(dataset_path, dry_run=False, workers=4):
    with open(dataset_path, encoding="utf-8") as f:
        tiles = json.load(f)
    if not tiles:
        sys.exit(f"Empty dataset {dataset_path}, nothing to monitor")

    # un jeu de test plus petit que le seuil doit quand meme pouvoir signaler une panne totale
    threshold = min(FAILURE_THRESHOLD, len(tiles))
    print(f"Monitoring {GEOSERVER_WMS_URL} on {len(tiles)} tile(s), outage from {threshold} failure(s)")
    with ThreadPoolExecutor(max_workers=workers) as pool:
        errors = list(pool.map(check_tile, tiles))

    failures = sum(1 for error in errors if error)
    is_down = failures >= threshold
    status = "KO" if is_down else "OK"
    message = f"{len(tiles) - failures}/{len(tiles)} image(s) retrieved"
    print(f"{NAME} status={status} : {message}")
    write_step_summary(tiles, errors, status, message)

    if dry_run:
        print("--dry-run : Instatus is not updated")
        return

    page_id = os.environ["INSTATUS_GEOSERVER_PAGE_ID"]
    component_id = os.environ["GEOSERVER_COMPONENT_ID"]
    instatus = build_session({"Authorization": f"Bearer {os.environ['INSTATUS_API_KEY']}",
                              "Content-Type": "application/json"})
    components = fetch_components_statuses(instatus, page_id)
    if component_id not in components:
        sys.exit(f"Component {component_id} not found on Instatus page {page_id}")
    incident_id = fetch_active_incidents(instatus, page_id).get(component_id)
    print(f"Component {component_id} status={components[component_id]}, active incident={incident_id}")
    update_instatus_from_templates(instatus, page_id, component_id, is_down, incident_id)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dataset", default=DATASET_PATH, help=f"tuiles a tester (defaut: {DATASET_PATH})")
    parser.add_argument("--dry-run", action="store_true", help="n'appelle pas Instatus, affiche seulement les resultats")
    parser.add_argument("--workers", type=int, default=4, help="tuiles testees en parallele (defaut: 4)")
    args = parser.parse_args()
    instatus_geoserver_monitoring(args.dataset, dry_run=args.dry_run, workers=args.workers)


if __name__ == "__main__":
    main()
