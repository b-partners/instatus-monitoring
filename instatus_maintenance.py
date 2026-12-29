"""
Met tous les composants des pages HD, LD et LiDAR HD en maintenance, ou termine cette maintenance.

  start : tous les composants passent UNDERMAINTENANCE ; les monitorings les ignorent
  end   : les composants UNDERMAINTENANCE repassent OPERATIONAL, ou PARTIALOUTAGE si un incident est encore ouvert
          (le controle suivant le resout ou le garde ouvert)

Une requete par composant : la cle API n'a pas acces aux maintenances planifiees d'Instatus (403 route_not_allowed).

Usage :
  python instatus_maintenance.py start --page LiDAR --dry-run
"""
import argparse
import os
import sys

import requests

from components_monitoring import MAINTENANCE, fetch_components, set_status
from threed.instatus_3d_monitoring import OPERATIONAL, OUTAGE, build_session, fetch_active_incidents

PAGES = {"HD": "INSTATUS_HD_LAYER_PAGE_ID", "LD": "INSTATUS_LD_LAYER_PAGE_ID", "LiDAR": "INSTATUS_LIDAR_HD_PAGE_ID"}
ALL_PAGES = "Toutes"
CHECKED_FIELDS = ("name", "description", "order", "showUptime", "group")


def target_status(action, component, incidents):
    """Statut a donner au composant, None s'il n'y a rien a changer."""
    if action == "start":
        return None if component["status"] == MAINTENANCE else MAINTENANCE
    if component["status"] != MAINTENANCE:
        return None
    return OUTAGE if component["id"] in incidents else OPERATIONAL


def check_first_update(session, page_id, before, status):
    """La doc ne dit pas si la mise a jour garde les autres champs : on le verifie avant de toucher aux suivants."""
    after = fetch_components(session, page_id)[before["id"]]
    changed = [field for field in CHECKED_FIELDS if after.get(field) != before.get(field)]
    if changed or after["status"] != status:
        sys.exit(f"Stopped after {before['name']} : status={after['status']}, fields changed by Instatus : {changed}")


def update_page(session, action, page, page_id, dry_run):
    components = [c for c in fetch_components(session, page_id).values() if not c.get("archived")]
    incidents = fetch_active_incidents(session, page_id) if action == "end" else {}
    updates = [(c, status) for c in components if (status := target_status(action, c, incidents))]
    print(f"[{page}] {len(updates)}/{len(components)} component(s) to update")
    for i, (component, status) in enumerate(updates):
        if not dry_run:
            set_status(session, page_id, component, status)
            if i == 0:
                check_first_update(session, page_id, component, status)
        print(f"[{page}] {component['name']} : {component['status']} -> {status}", flush=True)
    return f"{len(updates)}/{len(components)} {'a modifier (test)' if dry_run else 'modifies'}"


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=["start", "end"])
    parser.add_argument("--page", choices=[ALL_PAGES, *PAGES], default=ALL_PAGES)
    parser.add_argument("--dry-run", action="store_true", help="lit Instatus sans rien modifier")
    args = parser.parse_args()

    session = build_session({"Authorization": f"Bearer {os.environ['INSTATUS_API_KEY']}",
                             "Content-Type": "application/json"})
    lines = []
    for page in PAGES if args.page == ALL_PAGES else [args.page]:
        try:
            lines.append(f"| {page} | {update_page(session, args.action, page, os.environ[PAGES[page]].strip(), args.dry_run)} |")
        except requests.exceptions.RequestException as e:
            # inutile d'insister sur les autres composants : relancer l'action reprend ceux qui restent
            sys.exit(f"[{page}] stopped : {e} {e.response.text[:300] if e.response is not None else ''}")
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(f"## Maintenance : {args.action}\n\n| Page | Composants |\n|---|---|\n" + "\n".join(lines) + "\n")


if __name__ == "__main__":
    main()
