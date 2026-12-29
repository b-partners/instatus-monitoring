"""
Planifie une maintenance Instatus sur tous les composants des pages HD, LD et LiDAR HD (une requete par page).

Instatus demarre et termine la maintenance aux dates choisies. Pendant ce temps les monitorings n'ouvrent pas
d'incident : ils n'agissent que sur les composants OPERATIONAL ou PARTIALOUTAGE.

Usage (dates dans le fuseau --timezone) :
  python instatus_maintenance.py --page HD --start "2027-01-15 22:00" --end "2027-01-16 02:00" --dry-run
"""
import argparse
import os
import sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import requests

from components_monitoring import fetch_components
from threed.instatus_3d_monitoring import (
    INSTATUS_BASE_URL_V1, INSTATUS_BASE_URL_V2, build_session, fetch_active_incidents,
)

PAGES = {"HD": "INSTATUS_HD_LAYER_PAGE_ID", "LD": "INSTATUS_LD_LAYER_PAGE_ID", "LiDAR": "INSTATUS_LIDAR_HD_PAGE_ID"}
ALL_PAGES = "Toutes"
NAME = "Scheduled maintenance"
DEFAULT_MESSAGE = "A maintenance is scheduled, the service may be unavailable."
DATE_FORMAT = "%Y-%m-%d %H:%M"
MAINTENANCE = "UNDERMAINTENANCE"


def parse_date(text, zone):
    try:
        return datetime.strptime(text.strip(), DATE_FORMAT).replace(tzinfo=ZoneInfo(zone)).astimezone(timezone.utc)
    except ValueError:
        sys.exit(f"Invalid date '{text}', expected YYYY-MM-DD HH:MM (example : 2027-01-15 22:00)")


def parse_period(start_text, end_text, zone):
    now = datetime.now(timezone.utc).replace(microsecond=0)
    start = parse_date(start_text, zone) if start_text.strip() else now
    end = parse_date(end_text, zone)
    if start < now - timedelta(minutes=15):
        sys.exit("The start date is in the past : leave it empty to start now")
    if end <= max(start, now):
        sys.exit("The end date must be after the start date")
    return start, end


def iso(date):
    return date.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def is_already_planned(session, page_id, start):
    """Evite un doublon si l'action est relancee avec la meme date de debut."""
    response = session.get(f"{INSTATUS_BASE_URL_V2}/{page_id}/maintenances", params={"page": 1, "per_page": 100}, timeout=60)
    response.raise_for_status()
    return any(m.get("name") == NAME and m.get("status") != "COMPLETED" and (m.get("start") or "")[:16] == iso(start)[:16]
               for m in response.json())


def plan_maintenance(session, page, page_id, start, end, message, notify, dry_run):
    components = {i: c for i, c in fetch_components(session, page_id).items() if not c.get("archived")}
    if not components:
        return "KO : no component on this page"
    with_incident = [c["name"] for i, c in components.items() if i in fetch_active_incidents(session, page_id)]
    if with_incident:
        print(f"::warning::{page} : incident already open on {', '.join(with_incident)}. "
              "Resolve it on Instatus, the monitoring may not do it after the maintenance")
    if is_already_planned(session, page_id, start):
        return "SKIP : maintenance already planned at this date"
    if dry_run:
        return f"dry run : {len(components)} component(s) would be under maintenance"

    has_started = start <= datetime.now(timezone.utc)
    response = session.post(f"{INSTATUS_BASE_URL_V1}/{page_id}/maintenances", json={
        "name": NAME, "message": message, "components": list(components),
        "start": iso(start), "end": iso(end), "duration": round((end - start).total_seconds() / 60),
        "status": "INPROGRESS" if has_started else "NOTSTARTEDYET", "autoStart": True, "autoEnd": True,
        "notify": notify, "notifyStart": notify, "notifyEnd": notify, "notifyEarly": False,
        "statuses": [{"id": component_id, "status": MAINTENANCE} for component_id in components],
    }, timeout=60)
    response.raise_for_status()
    created = response.json()

    # la doc Instatus ne precise ni le fuseau des dates, ni quand les statuts sont appliques : on verifie
    if created.get("start") and created["start"][:16] != iso(start)[:16]:
        print(f"::warning::{page} : Instatus recorded start={created['start']} instead of {iso(start)}")
    count = sum(1 for i, c in fetch_components(session, page_id).items() if i in components and c["status"] == MAINTENANCE)
    if has_started and count < len(components):
        print(f"::warning::{page} : only {count}/{len(components)} component(s) are under maintenance")
    elif not has_started and count:
        print(f"::warning::{page} : {count} component(s) are already under maintenance, before the start date")
    return f"OK : maintenance {created.get('id')} on {len(components)} component(s)"


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--page", choices=[ALL_PAGES, *PAGES], default=ALL_PAGES)
    parser.add_argument("--start", default="", help="AAAA-MM-JJ HH:MM, vide = maintenant")
    parser.add_argument("--end", required=True, help="AAAA-MM-JJ HH:MM")
    parser.add_argument("--timezone", default="Europe/Paris")
    parser.add_argument("--message", default="")
    parser.add_argument("--notify", action="store_true", help="previent les abonnes des pages")
    parser.add_argument("--dry-run", action="store_true", help="lit Instatus sans rien creer")
    args = parser.parse_args()

    start, end = parse_period(args.start, args.end, args.timezone)
    zone = ZoneInfo(args.timezone)
    period = f"{start.astimezone(zone):{DATE_FORMAT}} -> {end.astimezone(zone):{DATE_FORMAT}} ({args.timezone})"
    print(f"Maintenance {period}")
    session = build_session({"Authorization": f"Bearer {os.environ['INSTATUS_API_KEY']}",
                             "Content-Type": "application/json"})
    results = {}
    for page in PAGES if args.page == ALL_PAGES else [args.page]:
        page_id = os.environ.get(PAGES[page], "").strip()
        try:
            results[page] = plan_maintenance(session, page, page_id, start, end, args.message.strip() or DEFAULT_MESSAGE,
                                             args.notify, args.dry_run) if page_id else f"KO : {PAGES[page]} is missing"
        except requests.exceptions.RequestException as e:
            detail = e.response.text[:200] if e.response is not None else ""
            results[page] = f"KO : {type(e).__name__} {e.response.status_code if e.response is not None else ''} {detail}"
        print(f"[{page}] {results[page]}")

    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(f"## Maintenance {period}\n\n| Page | Resultat |\n|---|---|\n"
                    + "".join(f"| {page} | {result.replace('|', ' ')} |\n" for page, result in results.items()))
    if any(result.startswith("KO") for result in results.values()):
        sys.exit(1)


if __name__ == "__main__":
    main()
