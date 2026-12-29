"""
Logique commune aux monitorings qui ont un composant Instatus par element (couches HD, couches LD, LiDAR HD).

Le jeu de test vient du depot ; les incidents ouverts sont relus sur Instatus a chaque execution, il n'y a donc aucun
etat a sauvegarder :
  KO, composant OPERATIONAL, sans incident    -> cree un incident (un seul, groupe, si plus de la moitie est KO)
  OK, composant PARTIALOUTAGE, sans incident  -> remet le composant OPERATIONAL
  incident ouvert, tous ses composants OK     -> resout l'incident
  incident ouvert, une partie seulement OK    -> met a jour les composants, l'incident reste ouvert
"""
import argparse
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import requests

from threed.instatus_3d_monitoring import (
    INSTATUS_BASE_URL_V1, INSTATUS_BASE_URL_V2, OPERATIONAL, OUTAGE, build_session, fetch_active_incidents, log,
)

MAINTENANCE = "UNDERMAINTENANCE"


def load_dataset(path):
    with open(path, encoding="utf-8") as f:
        items = json.load(f)
    if not items:
        sys.exit(f"Empty dataset {path}, nothing to monitor")
    return items


def check_items(items, find_error, workers):
    """Erreur de chaque element (None si OK), dans l'ordre du jeu de test."""
    def check(item):
        start = time.time()
        try:
            error = find_error(item)
        except Exception as e:  # un element ne doit pas empecher de controler les autres
            error = f"{type(e).__name__} : {e}"
        log(item["layer"], f"{'KO : ' + error if error else 'OK'} ({time.time() - start:.1f}s)")
        return error

    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(check, items))


def write_step_summary(name, items, errors):
    """Tableau des elements dans le resume du job GitHub Actions (sans effet en local)."""
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not summary_path:
        return
    failures = sum(1 for error in errors if error)
    lines = [f"## {name} : {len(items) - failures}/{len(items)} OK", "", "| Element | Adresse | Resultat |", "|---|---|---|"]
    for item, error in sorted(zip(items, errors), key=lambda pair: pair[1] is None):
        cells = [item["layer"], item["address"], error or "OK"]
        lines.append("| " + " | ".join(c.replace("|", "\\|").replace("\n", " ") for c in cells) + " |")
    with open(summary_path, "a", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def fetch_components(session, page_id):
    """{ component_id: composant } de la page."""
    response = session.get(f"{INSTATUS_BASE_URL_V2}/{page_id}/components", params={"page": 1, "per_page": 100}, timeout=60)
    response.raise_for_status()
    return {component["id"]: component for component in response.json()}


def create_incident(session, page_id, title, message, component_ids):
    response = session.post(f"{INSTATUS_BASE_URL_V1}/{page_id}/incidents", json={
        "name": title, "message": message, "components": component_ids, "status": "INVESTIGATING", "notify": True,
        "statuses": [{"id": component_id, "status": OUTAGE} for component_id in component_ids],
    }, timeout=60)
    response.raise_for_status()
    return response.json()["id"]


def update_incident(session, page_id, incident_id, status, message, statuses, notify):
    session.post(f"{INSTATUS_BASE_URL_V1}/{page_id}/incidents/{incident_id}/incident-updates", json={
        "message": message, "started": datetime.now(timezone.utc).isoformat(), "components": list(statuses),
        "status": status, "notify": notify,
        "statuses": [{"id": component_id, "status": s} for component_id, s in statuses.items()],
    }, timeout=60).raise_for_status()


def set_status(session, page_id, component, status):
    # les champs existants sont renvoyes : la doc ne dit pas si un corps partiel les conserve
    body = {k: component[k] for k in ("name", "description", "order", "showUptime") if component.get(k) is not None}
    session.put(f"{INSTATUS_BASE_URL_V2}/{page_id}/components/{component['id']}", json={**body, "status": status},
                timeout=60).raise_for_status()


def plan_updates(name, items, errors, components, incidents, texts):
    """Liste de (description, fonction(session, page_id)) : une seule requete par incident, quel que soit son nombre d'elements."""
    actions, new_failures, by_incident = [], [], {}
    for item, error in zip(items, errors):
        component = components.get(item["componentId"])
        if not component:
            print(f"::warning::{item['layer']} : component {item['componentId']} not found on Instatus")
            continue
        if component["status"] == MAINTENANCE:
            print(f"[SKIP] {item['layer']} : under maintenance")
            continue
        entry = (item, error, component)
        incident_id = incidents.get(component["id"])
        if incident_id:
            by_incident.setdefault(incident_id, []).append(entry)
        elif error and component["status"] == OPERATIONAL:
            new_failures.append(item)
        elif not error and component["status"] == OUTAGE:
            actions.append((f"[RESET] {item['layer']} : OPERATIONAL, no open incident",
                            lambda s, p, c=component: set_status(s, p, c, OPERATIONAL)))

    for incident_id, entries in by_incident.items():
        failing = [item for item, error, _ in entries if error]
        in_outage = [component["id"] for _, _, component in entries if component["status"] == OUTAGE]
        if not failing and in_outage:
            message = texts(entries[0][0])[2] if len(entries) == 1 else f"{name} : all {len(entries)} components are available"
            statuses = {component["id"]: OPERATIONAL for _, _, component in entries}
            actions.append((f"[RESOLVE] incident {incident_id} ({len(entries)} component(s))",
                            lambda s, p, i=incident_id, m=message, st=statuses: update_incident(s, p, i, "RESOLVED", m, st, True)))
            continue
        # incident partage : seuls les composants dont l'etat a change sont mis a jour, l'incident reste ouvert
        changed = {component["id"]: OUTAGE if error else OPERATIONAL for _, error, component in entries
                   if component["status"] == (OPERATIONAL if error else OUTAGE)}
        if failing and changed:
            message = f"{len(entries) - len(failing)}/{len(entries)} components available, still unavailable : " \
                      + ", ".join(item["layer"] for item in failing)
            actions.append((f"[UPDATE] incident {incident_id} ({len(changed)} component(s) changed)",
                            lambda s, p, i=incident_id, m=message, st=changed: update_incident(s, p, i, "IDENTIFIED", m, st, False)))
        else:
            print(f"[SKIP] incident {incident_id} kept open ({len(failing)} component(s) KO)")

    failures = sum(1 for error in errors if error)
    if len(new_failures) > 1 and failures > len(items) / 2:
        # panne generale : un seul incident au lieu d'un par element
        message = f"{failures}/{len(items)} unavailable : " + ", ".join(item["layer"] for item in new_failures)
        ids = [item["componentId"] for item in new_failures]
        actions.append((f"[CREATE] grouped incident ({len(ids)} component(s))",
                        lambda s, p: create_incident(s, p, f"{name} unavailable", message, ids)))
    else:
        for item in new_failures:
            title, unavailable, _ = texts(item)
            actions.append((f"[CREATE] {item['layer']}",
                            lambda s, p, t=title, m=unavailable, c=item["componentId"]: create_incident(s, p, t, m, [c])))
    return actions


def update_components(session, page_id, name, items, errors, texts):
    """`texts(item)` donne (titre de l'incident, message d'indisponibilite, message de retour a la normale)."""
    components = fetch_components(session, page_id)
    incidents = fetch_active_incidents(session, page_id)
    problems = []
    for description, run in plan_updates(name, items, errors, components, incidents, texts):
        try:
            run(session, page_id)
            print(description)
        except requests.exceptions.RequestException as e:
            problems.append(f"{description} : {e}")
    if problems:
        sys.exit("Instatus update failed for :\n" + "\n".join(problems))


def monitor_components(name, dataset_path, page_id_env, find_error, texts, check_errors=None):
    """
    Point d'entree des scripts. `check_errors(errors)` peut arreter le job avant toute mise a jour d'Instatus quand
    les echecs viennent du monitoring lui-meme.
    """
    parser = argparse.ArgumentParser(description=f"Monitoring {name} sur Instatus")
    parser.add_argument("--dry-run", action="store_true", help="n'appelle pas Instatus, affiche seulement les resultats")
    parser.add_argument("--workers", type=int, default=4, help="elements testes en parallele (defaut: 4)")
    args = parser.parse_args()

    items = load_dataset(dataset_path)
    print(f"Monitoring {name} on {len(items)} item(s) from {dataset_path}, {args.workers} in parallel")
    errors = check_items(items, find_error, args.workers)
    print(f"{name} : {sum(1 for error in errors if not error)}/{len(items)} OK")
    write_step_summary(name, items, errors)
    if check_errors:
        check_errors(errors)

    if args.dry_run:
        print("--dry-run : Instatus is not updated")
        return
    session = build_session({"Authorization": f"Bearer {os.environ['INSTATUS_API_KEY']}",
                             "Content-Type": "application/json"})
    update_components(session, os.environ[page_id_env], name, items, errors, texts)
