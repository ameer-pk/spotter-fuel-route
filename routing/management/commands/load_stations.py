from django.core.management.base import BaseCommand

from routing.services.station_loader import load_stations


class Command(BaseCommand):
    help = "Load the supplied fuel-price CSV into the FuelStation table."

    def handle(self, *args, **options):
        summary = load_stations(verbose=True)
        if summary["unknown_cities"]:
            self.stdout.write(
                "Unknown towns: " + ", ".join(sorted(set(summary["unknown_cities"])))
            )
