# Otakuverse
#### Video Demo:  https://youtu.be/Lyn2dZuL8tU
#### Description:

Otakuverse is a bilingual web application for discovering anime-related titles and keeping track of what to watch. It combines a searchable catalog with personal watch lists and community features. The interface supports French and English, and a signed-in user can switch languages without changing the language of other accounts.

The project is designed around two related activities: organizing a personal anime library and sharing interests with other fans. A title can be explored through its details page, saved for later, marked as watched, or rated with a like or dislike. Those choices help shape recommendations. Community pages add discussions, private messages, fan art, and user profiles so the catalog can be used as a shared space rather than only as a list of titles.

## Main features

### Discover and filter the catalog

The catalog supports text search over French and English titles, alternate titles, and genres. Users can narrow results by media type: anime, films, or scans (manga and manhwa). Genre filters are populated from the catalog and can be searched, and pagination lets the user choose how many results to display on each page. Search and filter options are kept in the page URL so a result set can be bookmarked or shared.

Each title has a detail page containing the information available in the local catalog, such as alternate names, genres, synopsis, rating, release year, episode count, poster, and links to viewing or scan sources. The data model includes fields for AniList and Kitsu identifiers and URLs as well as Anime-Sama and Aniverse scan links. The exact fields shown depend on what is present for that entry; catalog records are not guaranteed to have every field filled in.

### Personal tracking and recommendations

Registered users can keep a **To watch** list and a **Watched** list. The same title can be moved between these states from the catalog or its detail page. Users can also like or dislike entries and discuss a title in its comments. Recommendations use a user's likes, dislikes, watched titles, watch list, genres, and catalog ratings to rank other eligible titles. They are generated from those signals and are not editorial or guaranteed matches.

### Community

The social area provides user search, profiles, friend requests, and private messages. The debates area lets members create topics and reply to them. Debate text can be translated between French and English; translations are cached in the database to avoid repeating the same translation request. The fan art area accepts image and video uploads and supports comments and replies. Users can also report community content for moderator review.

### Accounts, language, and customization

Accounts support registration, sign-in, password changes, profile details, avatars, and account deletion. The selected interface language is stored in the user's session. Users can choose a built-in background or upload a custom image/video wallpaper. Custom uploads are saved to a shared wallpaper gallery so other signed-in members can preview and select them for their own accounts. The application limits each incoming request to 100 MiB; some individual import flows apply a smaller limit.

Age and role checks restrict mature catalog entries and themes. Moderation pages provide account role management, bans, and review of reports or title submissions. Some pages and actions require a signed-in account.

## How the application is organized

Otakuverse is a server-rendered Flask application. `app.py` defines the routes, validates form submissions, applies account and age rules, queries the database, and prepares data for each page. Jinja templates in `templates/` render the HTML. `layout.html` contains the shared navigation and background, while page templates provide the catalog, account, detail, social, debate, and moderation views. Styles and media are in `static/`.

SQLite stores both catalog content and community data. The main `anime` table contains titles and metadata. User-related tables store accounts and tracking preferences; other tables store comments, reactions, messages, friendships, debates, notifications, reports, and shared wallpapers. A full-text search index supports catalog search. On startup, the application creates or updates supporting tables and indexes, and normalizes some genre labels for consistent filtering. The included `anime.db` contains the catalog and is required for a useful local run; it is not an empty schema-only database.

Flask-Session stores server-side sessions in the local filesystem. Uploaded profile images, fan art, and wallpapers are written under `static/uploads/`. The `anime_sama_genres.json` file supplies the genre vocabulary used by the catalog filters and must remain beside `app.py`.

## Technology

- Python 3
- Flask for routing, request handling, and rendering
- Jinja for HTML templates
- SQLite accessed through the CS50 SQL library
- Flask-Session for filesystem-backed sessions
- Requests for outbound HTTP requests, including debate translation
- Bootstrap and project-specific CSS for the interface

## Run locally

Run these commands from the `project/` directory with Python 3 installed.

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
flask --app app run --debug
```

On Windows PowerShell, activate the environment with `\.venv\Scripts\Activate.ps1` instead of the `source` command. Then open the local address printed by Flask, usually `http://127.0.0.1:5000`. Create an account using the registration page to access account-specific pages.

The repository must include `anime.db`, `anime_sama_genres.json`, `helpers.py`, the `templates/` directory, and the relevant `static/` assets. The database is opened from the application directory. Keep a backup of `anime.db` before replacing it or making manual database changes.

## Configuration and operating notes

For local development, the application has a fallback secret key. Before deploying anywhere beyond a private development environment, set a unique secret key in the environment:

```bash
export SECRET_KEY="replace-this-with-a-long-random-value"
```

The Flask development server is intended for local development, not production hosting. A public deployment should use a production WSGI server, HTTPS, persistent storage for the SQLite database and uploads, and a deployment-specific secret key. The application makes outbound requests for some features, so those features need network access. If a translation request fails, the discussion remains readable in its original language.

Uploads are restricted by file type in the relevant form and route. The global request limit is 100 MiB, while the Anime-Sama account-list importer separately accepts JSON exports up to 10 MiB. The database and uploaded files contain application data, so they should be backed up together when preserving a local installation.

## Project files

- `app.py` — Flask application, routes, database setup, validation, and application logic
- `helpers.py` — shared helper functions used by the Flask app
- `anime.db` — SQLite catalog and application database
- `anime_sama_genres.json` — genre vocabulary for catalog filtering
- `requirements.txt` — Python dependencies
- `templates/` — server-rendered pages
- `static/` — CSS, images, icons, and bundled background media
- `static/uploads/` — user-uploaded media created while the application runs
