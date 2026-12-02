from urllib.parse import quote_plus

from django.core.management.base import BaseCommand, CommandError

from VibraVid.provider.tmdb import tmdb_client
from VibraVid.services._base.tv_display_manager import find_tmdb_match
from VibraVid.utils import os_manager


class Command(BaseCommand):
    help = (
        "Check that TMDB is reachable with TMDB_API_KEY and, with --tv/--movie, show the TMDB id a title "
        "resolves to: the same lookup that fills %(tmdb_id) in OUTPUT.movie_format / episode_format."
    )

    def add_arguments(self, parser):
        kind = parser.add_mutually_exclusive_group()
        kind.add_argument("--tv", metavar="TITLE", help="Series/anime title as the provider shows it")
        kind.add_argument("--movie", metavar="TITLE", help="Movie title as the provider shows it")
        parser.add_argument("--year", help="Year as the provider shows it (series: the year of the first season)")

    def handle(self, *args, **options):
        ok, message = tmdb_client.check_connection()
        if not ok:
            raise CommandError(message)
        self.stdout.write(f"OK: {message}")

        title = options["tv"] or options["movie"]
        if not title:
            return
        media_type = "tv" if options["tv"] else "movie"
        year = options["year"]

        info = find_tmdb_match(title, year, media_type)
        if not info:
            search = f"https://www.themoviedb.org/search/{media_type}?query={quote_plus(title)}"
            raise CommandError(
                f"No TMDB {media_type} matches '{title}'" + (f" ({year})" if year else "") + ": with "
                f"OUTPUT.require_tmdb_id = true this download would be stopped. Look it up: {search}"
            )

        details = tmdb_client._make_request(f"{media_type}/{info['id']}", {"language": "it"}) or {}
        name = details.get("name") or details.get("title") or "?"
        original = details.get("original_name") or details.get("original_title")
        date = details.get("first_air_date") or details.get("release_date") or ""
        self.stdout.write(f"TMDB id:  {info['id']}  ->  https://www.themoviedb.org/{media_type}/{info['id']}")
        self.stdout.write(f"Title:    {name}" + (f" (original: {original})" if original and original != name else ""))
        self.stdout.write(f"Year:     {date[:4] or '?'}")
        folder_year = f" ({str(year).split('-')[0]})" if year else ""
        self.stdout.write(f"Folder:   {os_manager.get_sanitize_file(title)}{folder_year} [tmdbid-{info['id']}]")
