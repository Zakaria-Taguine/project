import os
import uuid
import json
import requests
import re
import sqlite3
import unicodedata
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from datetime import datetime
from urllib.parse import unquote, urlparse
# Supprime ces deux lignes :
# from cs50 import SQL
# from flask_session import Session

from flask import Flask, flash, jsonify, redirect, render_template, request, session, send_from_directory
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

from helpers import apology, login_required, lookup, usd

# Configure application
app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "otakuverse-local-development-key")
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 604800
app.config["TEMPLATES_AUTO_RELOAD"] = True

# Custom filter
app.jinja_env.filters["usd"] = usd

# Remplace Flask-Session (filesystem) par les sessions cookie natives de Flask :
app.config["SESSION_PERMANENT"] = False

# Adaptateur SQLite compatible avec la syntaxe db.execute() de CS50
DB_PATH = ":memory:"

class SimpleDB:
    def __init__(self, path):
        self.path = path
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row

    def execute(self, query, *args):
        cur = self.conn.cursor()
        cur.execute(query, args)
        stripped = query.strip().upper()
        if stripped.startswith("SELECT") or stripped.startswith("WITH"):
            return [dict(row) for row in cur.fetchall()]
        self.conn.commit()
        return cur.lastrowid

db = SimpleDB(DB_PATH)
class SimpleDB:
    def __init__(self, path):
        self.path = path

    def execute(self, query, *args):
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        cur.execute(query, args)
        stripped = query.strip().upper()
        if stripped.startswith("SELECT") or stripped.startswith("WITH"):
            rows = [dict(row) for row in cur.fetchall()]
            conn.close()
            return rows
        conn.commit()
        last_id = cur.lastrowid
        conn.close()
        return last_id

db = SimpleDB(DB_PATH)
# Keep the catalog's genre filters readable when imported records use a mix of
# French/English labels, inconsistent capitalization, or site navigation text.
GENRE_ALIASES = {
    "action": "Action", "adventure": "Adventure", "aventure": "Adventure",
    "comedy": "Comedy", "comédie": "Comedy", "com?die": "Comedy",
    "drama": "Drama", "drame": "Drama", "fantasy": "Fantasy",
    "fantastique": "Fantasy", "horror": "Horror", "horreur": "Horror",
    "mystery": "Mystery", "mystère": "Mystery", "myst?re": "Mystery",
    "psychological": "Psychological", "psychologique": "Psychological",
    "sci-fi": "Sci-Fi", "science-fiction": "Sci-Fi", "science fiction": "Sci-Fi",
    "slice of life": "Slice of Life", "sport": "Sports", "sports": "Sports",
    "supernatural": "Supernatural", "surnaturel": "Supernatural",
    "historical": "Historical", "historique": "Historical",
    "sh?nen": "Shounen", "shonen": "Shounen", "shônen": "Shounen",
    "shōnen": "Shounen", "shoujo": "Shoujo", "shôjo": "Shoujo",
    "mahou shoujo": "Magical Girl", "magical girl": "Magical Girl",
    "mecha": "Mecha", "mechas": "Mecha", "music": "Music",
    "musique": "Music", "romance": "Romance", "school": "School",
    "school life": "School Life", "martial arts": "Martial Arts",
    "arts martiaux": "Martial Arts", "game": "Game", "jeux vidéo": "Game",
    "monsters": "Monster", "monster": "Monster", "monstres": "Monster",
    "vampires": "Vampire", "vampire": "Vampire", "zombies": "Zombie",
    "zombie": "Zombie", "aliens / extra": "Aliens",
    "aliens / extra-terrestres": "Aliens",
}
NON_GENRE_TAGS = {
    "anime", "anime sama", "anime-sama", "scan", "streaming", "streaming scan",
    "streaming sans pubs", "streaming vostfr", "streaming vf", "sans pubs",
    "vostfr", "vf", "anime scan",
}


def normalize_genre_list(value):
    """Deduplicate and clean comma-separated catalog genre tags."""
    result = []
    seen = set()
    for raw in re.split(r"[,\n\r]+", value or ""):
        label = re.sub(r"\s+", " ", raw).strip(" \t\u00a0")
        key = label.casefold()
        if not label or key in NON_GENRE_TAGS:
            continue
        label = GENRE_ALIASES.get(key, label)
        key = label.casefold()
        if key not in seen:
            seen.add(key)
            result.append(label)
    return ", ".join(result)


def submitted_genres():
    """Read checkbox themes and keep compatibility with the old comma field."""
    values = request.form.getlist("genre")
    return normalize_genre_list(", ".join(values))


try:
    with open(Path(__file__).with_name("anime_sama_genres.json"), encoding="utf-8") as genre_file:
        ANIME_SAMA_GENRES = json.load(genre_file)
except FileNotFoundError:
    ANIME_SAMA_GENRES = list(GENRE_ALIASES.values())


def genre_key(value):
    cleaned = re.sub(r"\s+", " ", value or "").strip()
    return GENRE_ALIASES.get(cleaned.casefold(), cleaned).casefold()

# Keep titles deliberately removed from the seed catalog from being reinserted.
db.execute(
    "CREATE TABLE IF NOT EXISTS unavailable_anime_titles "
    "(title TEXT PRIMARY KEY COLLATE NOCASE)"
)



def optimize_database():
    """Create lightweight indexes once at startup for frequent catalog queries."""
    connection = sqlite3.connect(DB_PATH)
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA synchronous=NORMAL")
    connection.execute("PRAGMA temp_store=MEMORY")
    connection.execute("PRAGMA cache_size=-32768")
    connection.execute("CREATE INDEX IF NOT EXISTS idx_anime_rating ON anime(rating DESC)")
    connection.execute("CREATE INDEX IF NOT EXISTS idx_anime_genre ON anime(genre)")
    connection.execute("CREATE INDEX IF NOT EXISTS idx_anime_title ON anime(title COLLATE NOCASE)")
    rows = connection.execute("SELECT id, genre FROM anime").fetchall()
    for anime_id, genre in rows:
        cleaned = normalize_genre_list(genre)
        if cleaned != (genre or ""):
            connection.execute("UPDATE anime SET genre = ? WHERE id = ?", (cleaned, anime_id))
    try:
        connection.execute(
            "CREATE VIRTUAL TABLE IF NOT EXISTS anime_search USING fts5("
            "anime_id UNINDEXED, title, alternate_titles, genre, "
            "tokenize='unicode61 remove_diacritics 2')"
        )
        anime_count = connection.execute("SELECT COUNT(*) FROM anime").fetchone()[0]
        indexed_count = connection.execute("SELECT COUNT(*) FROM anime_search").fetchone()[0]
        if indexed_count != anime_count:
            connection.execute("DELETE FROM anime_search")
            connection.execute(
                "INSERT INTO anime_search(rowid, anime_id, title, alternate_titles, genre) "
                "SELECT id, id, title, COALESCE(alternate_titles, ''), COALESCE(genre, '') FROM anime"
            )
        connection.execute("DROP TRIGGER IF EXISTS anime_search_insert")
        connection.execute("DROP TRIGGER IF EXISTS anime_search_update")
        connection.execute("DROP TRIGGER IF EXISTS anime_search_delete")
        connection.execute(
            "CREATE TRIGGER anime_search_insert AFTER INSERT ON anime BEGIN "
            "INSERT INTO anime_search(rowid, anime_id, title, alternate_titles, genre) "
            "VALUES (NEW.id, NEW.id, NEW.title, COALESCE(NEW.alternate_titles, ''), COALESCE(NEW.genre, '')); END"
        )
        connection.execute(
            "CREATE TRIGGER anime_search_update AFTER UPDATE ON anime BEGIN "
            "DELETE FROM anime_search WHERE rowid = OLD.id;"
            "INSERT INTO anime_search(rowid, anime_id, title, alternate_titles, genre) "
            "VALUES (NEW.id, NEW.id, NEW.title, COALESCE(NEW.alternate_titles, ''), COALESCE(NEW.genre, '')); END"
        )
        connection.execute(
            "CREATE TRIGGER anime_search_delete AFTER DELETE ON anime BEGIN "
            "DELETE FROM anime_search WHERE rowid = OLD.id; END"
        )
    except sqlite3.OperationalError:
        connection.execute("DROP TABLE IF EXISTS anime_search")
    connection.commit()
    connection.close()


optimize_database()


def anime_search_words(value):
    normalized = unicodedata.normalize("NFKD", value or "")
    normalized = "".join(char for char in normalized if not unicodedata.combining(char))
    return re.sub(r"[^a-z0-9]+", " ", normalized.lower()).strip()


ANIME_SEARCH_CACHE = {}
ANIME_SEARCH_CACHE_MAX = 500


def get_cached_anime_search(cache_key):
    cached = ANIME_SEARCH_CACHE.get(cache_key)
    if cached and cached[0] > time.monotonic():
        return cached[1]
    return None


def cache_anime_search(cache_key, value):
    ANIME_SEARCH_CACHE[cache_key] = (time.monotonic() + 300, value)
    if len(ANIME_SEARCH_CACHE) > ANIME_SEARCH_CACHE_MAX:
        ANIME_SEARCH_CACHE.pop(next(iter(ANIME_SEARCH_CACHE)), None)


def anime_matches_search(anime, query):
    query_words = anime_search_words(query)
    if not query_words:
        return False
    searchable = " ".join([
        anime.get("title", ""),
        anime.get("alternate_titles", ""),
        anime.get("genre", ""),
    ])
    searchable_words = anime_search_words(searchable)
    return query_words in searchable_words


def merge_alternate_titles(anime_id, existing_titles, new_titles):
    known_names = [name.strip() for name in str(existing_titles or "").split("|") if name.strip()]
    changed = False
    for name in new_titles:
        cleaned = str(name or "").strip()
        if cleaned and cleaned not in known_names:
            known_names.append(cleaned)
            changed = True
    if changed:
        db.execute(
            "UPDATE anime SET alternate_titles = ? WHERE id = ?",
            " | ".join(known_names),
            anime_id,
        )
    return " | ".join(known_names)

# Allowed image + video extensions for fan arts and custom wallpapers
ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg", "gif", "webp", "mp4", "webm"}

# Known English, French and shortened names stored in one pipe-separated column.
ANIME_ALTERNATE_NAMES = {
    "Solo Leveling": ["Ore dake Level Up na Ken", "Na Honjaman Level Up", "Solo Levelling", "Only I Level Up", "Je suis le seul à progresser", "SL"],
    "Tomb Raider King": ["Tomb Raider King Manhwa", "TRK"],
    "Tower of God": ["Kami no Tou", "Kami no Tō", "TOG"],
    "Jujutsu Kaisen": ["JJK", "Sorcery Fight", "Gegege no Kaisen"],
    "Jujutsu Kaisen Season 2": ["JJK Season 2", "Jujutsu Kaisen 2nd Season", "Sorcery Fight Season 2"],
    "Attack on Titan": ["Shingeki no Kyojin", "L'Attaque des Titans", "SnK", "AoT"],
    "Attack on Titan Season 2": ["Shingeki no Kyojin 2nd Season", "L'Attaque des Titans Saison 2", "AoT Season 2"],
    "Demon Slayer": ["Kimetsu no Yaiba", "Kimetsu no Yaiba Demon Slayer", "La poursuite des démons"],
    "My Hero Academia": ["Boku no Hero Academia", "Boku no Hīrō Akademia", "MHA", "BNHA"],
    "One Piece": ["OP", "Wan Pīsu", "Wanpiisu"],
    "Naruto": ["Naruto Shippuden", "Naruto Shippūden"],
    "Vinland Saga": ["VINLAND SAGA"],
    "Fullmetal Alchemist: Brotherhood": ["FMAB", "Full Metal Alchemist Brotherhood", "Hagane no Renkinjutsushi"],
    "Frieren: Beyond Journey's End": ["Sousou no Frieren", "Frieren", "Frieren et la fin du voyage"],
    "Kaiju No. 8": ["Kaijuu 8-gou", "Kaiju 8", "Monster #8"],
    "DanDaDan": ["Dandadan", "Dan Da Dan"],
    "One Punch Man": ["One Punch-Man", "OPM", "One-Punch Man", "Wanpanman"],
    "86 Eighty-Six": ["86", "Eighty Six", "Eighty-Six", "86 Eighty Six", "Eight Six", "Eightysix"],
    "A Place Further Than the Universe": ["Sora yori mo Tooi Basho", "A Place Further than the Universe", "Yorimoi", "Vers un endroit plus lointain", "Un endroit plus loin que l'univers"],
    "Akame ga Kill!": ["Akame ga Kiru", "Akamegakill", "Akame Kill", "Akame ga Kill"],
    "Assassination Classroom": ["Ansatsu Kyoshitsu", "Ansatsu Kyoushitsu", "Assassination Class Room", "La classe de l'assassinat"],
    "Bleach": ["BLEACH", "Bleach Thousand Year Blood War", "Bleach TYBW", "Bleach Thousand-Year Blood War Arc"],
    "Chainsaw Man": ["Chainsawman", "CSM", "Chainsaw Man Arc del Demonio", "L'homme tronçonneuse", "Homme tronçonneuse"],
    "Cowboy Bebop": ["Cowboy Bebop", "Kauboi Bibappu", "COWBOY BEBOP"],
    "Death Note": ["DN", "Deathnote", "Desu Noto", "DN anime"],
    "Dragon Ball": ["DB", "Doragon Boru", "Dragonball", "Dragon Ball Z", "DBZ"],
    "Hunter x Hunter": ["HxH", "Hunter Hunter", "Hunterxhunter", "Hunter X Hunter", "HUNTERxHUNTER"],
    "Mob Psycho 100": ["Mob Psycho", "Mob Psyco 100", "Mobu Saiko Hyaku", "Mob Saiko 100"],
    "Neon Genesis Evangelion": ["Evangelion", "Shinseiki Evangelion", "NGE", "Eva"],
    "No Game No Life": ["NGNL", "No Game No Life Zero", "No Game, No Life", "NGNL Zero"],
    "Overlord": ["Overlord Anime", "Over Lord", "Ovarodo"],
    "Re:Zero": ["Re Zero", "ReZero", "Re:Zero kara Hajimeru Isekai Seikatsu", "Re Zero Starting Life in Another World", "Réincarné dans un autre monde"],
    "Spy x Family": ["Spy Family", "SPYXFAMILY", "Spy X Family", "Spy x Family Anime", "Spy Family Code White"],
    "The Apothecary Diaries": ["Kusuriya no Hitorigoto", "Apothecary Diaries", "Les Carnets de l'apothicaire", "Journal apothicaire"],
    "The Eminence in Shadow": ["Kage no Jitsuryokusha ni Naritakute", "Shadow Eminence", "L'eminence de l'ombre", "Want to be a Power in the Shadows"],
    "Tokyo Ghoul": ["Tokyo Ghoul Root A", "Tokyo Ghoul re", "Tokyo Ghoul :re", "Toukyou Guuru", "TG"],
    "Blue Lock": ["BlueLock", "Burū Rokku", "Blue Rock", "Blue Lock Anime"],
    "Haikyuu!!": ["Haikyuu", "Haikyu", "Haikyu!!", "High Kyuu", "Haikyu to the Top"],
    "Sword Art Online": ["SAO", "Swordartonline", "Sodo Ato Onrain", "Sword Art Online Alicization", "SAO Alicization"],
    "My Dress-Up Darling": ["Sono Bisque Doll wa Koi wo Suru", "Bisque Doll", "My Dress Up Darling", "Marin Kitagawa"],
    "Mashle: Magic and Muscles": ["Mashle", "Mashle Magic", "Mashle Muscle Magic", "Mashle Magic and Muscle"],
    "Classroom of the Elite": ["Youkoso Jitsuryoku", "Welcome to the Classroom of the Elite", "COTE", "Elite Classroom"],
    "Black Clover": ["Blackclover", "Burakku Kuroba", "Black Clover anime", "BC"],
    "Dr. Stone": ["Doctor Stone", "Dr Stone", "Dr.Stone", "Doctor Suto:n", "Docteur Stone"],
    "JoJo's Bizarre Adventure": ["Jojo", "JoJo", "JoJos Bizarre Adventure", "JoJo's", "JoJo's Bizarre Adventure Stone Ocean", "JoJo no Kimyou na Bouken"],
    "Made in Abyss": ["Madeinabyss", "MIA", "Fabrique dans les Abysses"],
    "Mob Psycho 100 II": ["Mob Psycho 100 Season 2", "Mob Psycho 100 2nd Season", "MP100 Season 2", "Mob Psycho II"],
    "One Piece": ["OnePiece", "OP One Piece", "One Piece Anime", "Pirates Manga", "Wan Pisu", "Wanpisu"],
    "Your Name": ["Kimi no Na wa", "Kimi no Na wa.", "Your Name.", "Yourname", "Your Name anime"],
    "Weathering With You": ["Tenki no Ko", "Weathering with You", "Les enfants du temps", "Child of Weather"],
    "Demon Slayer: Kimetsu no Yaiba": ["Kimetsu no Yaiba", "Demon Slayer", "Demon Slayer Kimetsu no Yaiba", "La poursuite des démons", "Pourfendeurs de démons"],
    "Demon Slayer: Kimetsu no Yaiba Hashira Training Arc": ["Demon Slayer Hashira Training", "Hashira Training Arc", "Kimetsu no Yaiba Hashira Training", "Entraînement des piliers"],
    "Attack on Titan: The Final Season": ["Shingeki no Kyojin Final Season", "Attack on Titan Final Season", "AoT Final Season", "SNK Saison finale", "L'attaque des Titans saison finale"],
    "Jujutsu Kaisen Season 1": ["Jujutsu Kaisen", "JJK Season 1", "Jujutsu Kaisen Saison 1", "Sorcery Fight Season 1"],
    "Naruto": ["Naruto classique", "Naruto Shippūden", "Naruto Shippuden", "ナルト", "NARUTO -ナルト-"],
    "Bleach": ["Bleach: Sennen Kessen Hen", "Bleach: Thousand-Year Blood War", "BLEACH 千年血戦篇", "Bleach TYBW", "Bleach guerre sanglante"],
    "My Hero Academia": ["Boku no Hero Academia", "僕のヒーローアカデミア", "MHA", "BNHA", "My Hero Academia Saison 1"],
    "One Punch Man": ["One-Punch Man", "ワンパンマン", "Wanpanman", "OPM", "Tueur en un coup"],
    "Tokyo Revengers": ["Tokyo Manji Revengers", "東京リベンジャーズ", "Toukyou Ribenjaaazu", "Tokyo Revengers Saison 1"],
    "Demon Slayer": ["Kimetsu no Yaiba", "鬼滅の刃", "Demon Slayer: La voie du sabre", "Pourfendeur de démons", "La poursuite des démons"],
    "Hunter x Hunter": ["Hunter × Hunter", "ハンターハンター", "HUNTER×HUNTER", "HxH", "Hunter Hunter"],
    "Spy x Family": ["SPY×FAMILY", "スパイファミリー", "Spy Family", "Spy X Family", "Spy and Family"],
    "Chainsaw Man": ["チェンソーマン", "Chensoo Man", "L'homme tronçonneuse", "CSM"],
    "Tokyo Ghoul": ["Tokyo Ghoul Root A", "Tokyo Ghoul:re", "東京喰種トーキョーグール", "Toukyou Kushu", "TG"],
    "Steins;Gate": ["シュタインズ・ゲート", "Steins Gate", "STEINS;GATE", "Okabe", "S;G"],
    "Code Geass": ["Code Geass: Lelouch of the Rebellion", "コードギアス", "Code Geass Lelouch", "Code Geass Hangyaku no Lelouch"],
    "Death Parade": ["デス・パレード", "Death Parade Anime", "Desu Pareedo"],
    "Parasyte: The Maxim": ["Kiseijuu: Sei no Kakuritsu", "寄生獣 セイの格率", "Parasite", "Parasyte"],
    "Vinland Saga": ["ヴィンランド・サガ", "Vinland Saga Saison 1", "Vinland Saga Season 1"],
    "Erased": ["Boku dake ga Inai Machi", "僕だけがいない街", "La ville où je suis le seul à avoir disparu", "The Town Where Only I Was Missing"],
    "Angel Beats!": ["エンジェルビーツ", "Angel Beats", "Angel Beats! Anime"],
    "The Rising of the Shield Hero": ["Tate no Yuusha no Nariagari", "盾の勇者の成り上がり", "The Shield Hero", "Naofumi", "Éleveur du bouclier"],
    "That Time I Got Reincarnated as a Slime": ["Tensei Shitara Slime Datta Ken", "転生したらスライムだった件", "Tensei Slime", "Moi, quand je me réincarne en Slime", "TenSura"],
    "Hell's Paradise": ["Jigokuraku", "地獄楽", "Hell's Paradise: Jigokuraku", "Paradise de l'enfer", "Gabimaru"],
    "Ranking of Kings": ["Ousama Ranking", "王様ランキング", "Ranking of Kings: Le classement des rois", "Bojji"],
    "To Your Eternity": ["Fumetsu no Anata e", "不滅のあなたへ", "Fumetsu", "Immortel toi"],
    "Mushoku Tensei": ["Mushoku Tensei: Isekai Ittara Honki Dasu", "無職転生", "Sans emploi, réincarnation", "Mushoku Tensei: Jobless Reincarnation"],
    "Solo Leveling": ["Ore dake Level Up na Ken", "俺だけレベルアップな件", "Na Honjaman Level Up", "Only I Level Up", "Je suis le seul à progresser"],
    "The Seven Deadly Sins": ["Nanatsu no Taizai", "七つの大罪", "Seven Deadly Sins", "Les Sept Péchés capitaux", "7DS"],
    "Fairy Tail": ["フェアリーテイル", "Fairy Tail 100 Years Quest", "Fairy Tale"],
    "Sword Art Online": ["Sword Art Online", "ソードアート・オンライン", "SAO", "Sōdo Āto Onrain", "Swordart Online"],
    "Black Clover": ["Black Clover", "ブラッククローバー", "Burakku Kuroba", "Blackclover", "BC"],
    "Dr. Stone": ["Dr. Stone", "ドクターストーン", "Doctor Stone", "Docteur Stone", "Dr Stone"],
    "Made in Abyss": ["Made in Abyss", "メイドインアビス", "MIA", "Meido in Abisu"],
    "Monster": ["モンスター", "Monster Naoki Urasawa", "Monster Anime"],
    "Claymore": ["クレイモア", "Claymore Anime", "Kureimoa"],
    "Hellsing": ["Hellsing Ultimate", "ヘルシング", "Hellsing Ultimate OVA"],
    "Berserk": ["ベルセルク", "Kentaro Miura Berserk", "Berserk Golden Age"],
    "Cowboy Bebop": ["Cowboy Bebop", "カウボーイビバップ", "Kauboi Bibappu", "Cowboy Bebop Anime"],
    "Samurai Champloo": ["Samurai Champloo", "サムライチャンプルー", "Samurai Champlou"],
    "Dragon Ball": ["Dragon Ball", "ドラゴンボール", "Doragon Bōru", "Dragonball", "DB"],
    "Dragon Ball Z": ["Dragon Ball Z", "ドラゴンボールZ", "DBZ", "Doragon Bōru Zetto"],
    "Boruto: Naruto Next Generations": ["Boruto", "BORUTO", "ボルト", "Boruto Naruto Next Generations", "Naruto Next Generations"],
    "Blue Lock": ["Blue Lock", "ブルーロック", "Burū Rokku", "BlueRock", "Blue Lock Anime"],
    "Haikyuu!!": ["Haikyuu!!", "ハイキュー!!", "Haikyu!!", "Haikyu", "High Kyuu"],
    "Ao Haru Ride": ["Ao Haru Ride", "アオハライド", "Blue Spring Ride", "L'amour sauvage", "Un printemps bleu"],
    "Your Lie in April": ["Shigatsu wa Kimi no Uso", "四月は君の嘘", "La mélodie du mensonge", "Your Lie in April Anime", "Kimiuso"],
}

try:
    with sqlite3.connect(DB_PATH) as connection:
        columns = {row[1] for row in connection.execute("PRAGMA table_info(anime)")}
        if "alternate_titles" not in columns:
            connection.execute("ALTER TABLE anime ADD COLUMN alternate_titles TEXT DEFAULT ''")
        if "scan_url" not in columns:
            connection.execute("ALTER TABLE anime ADD COLUMN scan_url TEXT DEFAULT ''")
        if "aniverse_scan_url" not in columns:
            connection.execute("ALTER TABLE anime ADD COLUMN aniverse_scan_url TEXT DEFAULT ''")

        for title, names in ANIME_ALTERNATE_NAMES.items():
            rows = connection.execute(
                "SELECT id, alternate_titles FROM anime WHERE lower(title) = ?",
                (title.lower(),),
            ).fetchall()
            for anime_id, existing_names in rows:
                known_names = [name.strip() for name in (existing_names or "").split("|") if name.strip()]
                for name in names:
                    if name not in known_names:
                        known_names.append(name)
                connection.execute(
                    "UPDATE anime SET alternate_titles = ? WHERE id = ?",
                    (" | ".join(known_names), anime_id),
                )
except Exception as exc:
    print(f"Could not initialize alternate anime titles: {exc}")

# Change these values to configure the social widgets.
DISCORD_SERVER_ID = "1495530843484061888"
DISCORD_INVITE_URL = ""
YOUTUBE_WIDGETS = [
    {"name": "YahyAnime_VF", "channel_url": "https://www.youtube.com/@MykiA-17"},
    {"name": "Sumako", "channel_url": "https://www.youtube.com/@Sumako"},
    {"name": "Gaucha", "channel_url": "https://www.youtube.com/@GAUCHAYTB"},
    {"name": "Ace7ZX", "channel_url": "https://www.youtube.com/@ace7zx"},
]
RAP_MANGA_WIDGETS = [
    {"name": "Studio SCO", "channel_url": "https://www.youtube.com/@Studio-SCO"},
    {"name": "Zoro l'Frero", "channel_url": "https://www.youtube.com/@zorolfrerot"},
    {"name": "Negrito Senpai", "channel_url": "https://www.youtube.com/@NegritoSenpai"},
    {"name": "Cookiesan", "channel_url": "https://www.youtube.com/@LeMangaRap-Cookiesan"},
]

LANGUAGE_LABELS = {
    "fr": {
        "catalog": "Catalogue",
        "recommendations": "Recommandations",
        "fanarts": "Fan Arts / Créations",
        "search_anime": "Rechercher un anime...",
        "debates": "Débats",
        "social": "Social",
        "notifications": "Notifications",
        "mark_read": "Marquer comme lues",
        "no_notifications": "Aucune notification.",
        "moderation": "Modération",
        "account": "Compte",
        "logout": "Déconnexion",
        "register": "Inscription",
        "login": "Connexion",
        "language": "Langue",
        "toggle_navigation": "Afficher la navigation",
    },
    "en": {
        "catalog": "Catalog",
        "recommendations": "Recommendations",
        "fanarts": "Fan Arts / Creations",
        "search_anime": "Search for an anime...",
        "debates": "Debates",
        "social": "Social",
        "notifications": "Notifications",
        "mark_read": "Mark as read",
        "no_notifications": "No notifications.",
        "moderation": "Moderation",
        "account": "Account",
        "logout": "Log out",
        "register": "Sign up",
        "login": "Log in",
        "language": "Language",
        "toggle_navigation": "Toggle navigation",
    },
}

GENRE_LABELS_FR = {
    "Action": "Action", "Adventure": "Aventure", "Comedy": "Comédie",
    "Drama": "Drame", "Ecchi": "Ecchi", "Fantasy": "Fantastique",
    "Hentai": "Hentai", "Horror": "Horreur", "Mahou Shoujo": "Magical girl",
    "Mecha": "Mécha", "Music": "Musique", "Mystery": "Mystère",
    "Psychological": "Psychologique", "Romance": "Romance", "Sci-Fi": "Science-fiction",
    "Slice of Life": "Tranche de vie", "Sports": "Sport", "Supernatural": "Surnaturel",
    "Thriller": "Thriller", "Historical": "Historique", "Shounen": "Shōnen",
    "Shoujo": "Shōjo", "Magical Girl": "Magical girl", "Game": "Jeux vidéo",
    "Martial Arts": "Arts martiaux", "School": "École", "School Life": "Vie scolaire",
    "Monster": "Monstres", "Vampire": "Vampires", "Zombie": "Zombies",
    "Aliens": "Extraterrestres",
}
GENRE_LABELS_EN = {
    "Action": "Action", "Adolescence": "Coming of Age",
    "Aliens": "Aliens / Extraterrestrials", "Aliens / Extra-terrestres": "Aliens / Extraterrestrials",
    "Amitié": "Friendship", "Amour": "Love", "Apocalypse": "Apocalypse",
    "Art": "Art", "Arts martiaux": "Martial Arts", "Assassinat": "Assassination",
    "Autre monde": "Other World", "Aventure": "Adventure", "Combats": "Fighting",
    "Comédie": "Comedy", "Crime": "Crime", "Cyberpunk": "Cyberpunk",
    "Danse": "Dance", "Démons": "Demons", "Détective": "Detective", "Donghua": "Donghua",
    "Dragon": "Dragons", "Drame": "Drama", "Ecole": "School",
    "Elfe": "Elves", "Enquête": "Investigation", "Famille": "Family",
    "Futur": "Future", "Ghibli": "Ghibli",
    "Fantastique": "Supernatural Fantasy", "Fantômes": "Ghosts",
    "Gastronomie": "Food", "Guerre": "War", "Harcèlement": "Bullying",
    "Harem inversé": "Reverse Harem", "Histoire": "History",
    "Historique": "Historical", "Homosexualité": "LGBTQ+",
    "Horreur": "Horror", "Jeunesse": "Youth", "Jeux": "Games",
    "Jeux vidéo": "Video Games", "Journalisme": "Journalism",
    "Kaï": "Kaiju", "Magical girl": "Magical Girl", "Magie": "Magic",
    "Maladie": "Illness", "Mariage": "Marriage", "Mature": "Mature",
    "Mechas": "Mecha", "Médiéval": "Medieval", "Militaire": "Military",
    "Magical Girl": "Magical Girl",
    "Monde virtuel": "Virtual World", "Monstres": "Monsters",
    "Musique": "Music", "Mystère": "Mystery", "Nekketsu": "Hot-Blooded",
    "Ninjas": "Ninjas", "Nostalgie": "Nostalgia", "Paranormal": "Paranormal",
    "Philosophie": "Philosophy", "Pirates": "Pirates", "Police": "Police",
    "Politique": "Politics", "Post-apocalyptique": "Post-Apocalyptic",
    "Pouvoirs psychiques": "Psychic Powers", "Préhistoire": "Prehistory",
    "Prison": "Prison", "Psychologique": "Psychological", "Quotidien": "Slice of Life",
    "Religion": "Religion", "Réincarnation / Transmigration": "Reincarnation / Transmigration",
    "Samouraïs": "Samurai", "School Life": "School Life",
    "Science-Fantasy": "Science Fantasy", "Science-fiction": "Science Fiction",
    "Scientifique": "Science", "Seinen": "Seinen", "Shôjo": "Shoujo",
    "Shôjo-Ai": "Shoujo-Ai", "Shônen": "Shounen", "Shônen-Ai": "Shounen-Ai",
    "Société": "Society", "Sport": "Sports", "Super pouvoirs": "Superpowers",
    "Super-héros": "Superheroes", "Surnaturel": "Supernatural", "Survie": "Survival",
    "Survival game": "Survival Game", "Technologies": "Technology",
    "Tournois": "Tournaments", "Travail": "Work", "Vampires": "Vampires",
    "Vengeance": "Revenge", "Voyage": "Travel", "Voyage temporel": "Time Travel",
    "Yokai": "Yokai",
}


@app.template_global()
@app.template_filter("localize_genres")
def localize_genres(value, language):
    genres = [genre.strip() for genre in (value or "").split(",") if genre.strip()]
    if language == "fr":
        genres = [GENRE_LABELS_FR.get(genre, genre) for genre in genres]
    else:
        genres = [GENRE_LABELS_EN.get(genre, genre) for genre in genres]
    return genres


@app.context_processor
def social_widget_settings():
    discord_widget_enabled = False
    if DISCORD_SERVER_ID:
        try:
            response = requests.get(
                f"https://discord.com/api/guilds/{DISCORD_SERVER_ID}/widget.json",
                timeout=3,
            )
            discord_widget_enabled = response.ok
        except requests.RequestException:
            discord_widget_enabled = False
    current_user_role = ""
    if session.get("user_id"):
        current_user = db.execute(
            "SELECT role FROM users WHERE id = ?",
            session["user_id"],
        )
        if current_user:
            current_user_role = current_user[0].get("role") or "Kohai"
    return {
        "discord_server_id": DISCORD_SERVER_ID,
        "discord_invite_url": DISCORD_INVITE_URL,
        "discord_widget_enabled": discord_widget_enabled,
        "youtube_widgets": YOUTUBE_WIDGETS,
        "rap_manga_widgets": RAP_MANGA_WIDGETS,
        "current_user_role": current_user_role,
        "current_user_id": session.get("user_id"),
    }


@app.context_processor
def notification_settings():
    unread_count = 0
    notifications = []
    friend_request_count = 0
    if session.get("user_id"):
        unread_count = db.execute(
            "SELECT COUNT(*) AS count FROM notifications WHERE user_id = ? AND read_at IS NULL",
            session["user_id"],
        )[0]["count"]
        notifications = db.execute(
            """
            SELECT notifications.*, users.username AS actor_name
            FROM notifications
            JOIN users ON users.id = notifications.actor_id
            WHERE notifications.user_id = ? AND notifications.read_at IS NULL
            ORDER BY notifications.created_at DESC, notifications.id DESC
            LIMIT 5
            """,
            session["user_id"],
        )
        if session.get("language") == "en":
            english_notification_messages = {
                "friend_request": "sent you a friend request.",
                "friend_accept": "accepted your friend request.",
                "comment_reply": "replied to your comment.",
                "fanart_reply": "replied to your fan art comment.",
            }
            for notification in notifications:
                notification["display_message"] = english_notification_messages.get(
                    notification.get("type"), notification.get("message", "")
                )
        else:
            for notification in notifications:
                notification["display_message"] = notification.get("message", "")
        friend_request_count = db.execute(
            """
            SELECT COUNT(*) AS count FROM friendships
            WHERE receiver_id = ? AND status = 'pending'
            """,
            session["user_id"],
        )[0]["count"]
    return {
        "unread_notification_count": unread_count,
        "latest_notifications": notifications,
        "friend_request_count": friend_request_count,
    }


@app.context_processor
def language_settings():
    language = session.get("language", "fr")
    if language not in LANGUAGE_LABELS:
        language = "fr"

    def translate(key):
        return LANGUAGE_LABELS[language].get(key, key)

    return {
        "current_language": language,
        "t": translate,
    }


def fetch_source_image(anime):
    """Fetch an anime poster from its Anime-Sama or FrAnime source page."""
    for source_url in (anime.get("website_1"), anime.get("website_2")):
        if not source_url:
            continue
        try:
            response = requests.get(
                source_url,
                timeout=5,
                headers={"User-Agent": "Mozilla/5.0"},
            )
            response.raise_for_status()
            patterns = (
                r'<meta[^>]+(?:property=["\']og:image["\']|name=["\']twitter:image["\'])[^\>]+content=["\']([^"\']+)["\']',
                r'<meta[^>]+content=["\']([^"\']+)["\'][^\>]+(?:property=["\']og:image["\']|name=["\']twitter:image["\'])',
            )
            for pattern in patterns:
                match = re.search(pattern, response.text, re.I)
                if match:
                    return match.group(1)
        except requests.RequestException:
            continue
    return ""


def allowed_file(filename):
    """Return True if the filename has an allowed image/video extension."""

    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS


# Themes a user is allowed to pick
BASE_THEMES = ["luffy", "zoro", "naruto", "goku", "cyber", "nte"]
ECCHI_THEMES = ["ecchi", "ecchi-rose", "ecchi-neon", "ecchi-midnight"]
ALLOWED_THEMES = BASE_THEMES + ECCHI_THEMES

FALLBACK_STORIES = {
    "Solo Leveling": "Sung Jinwoo est considéré comme le chasseur le plus faible au monde. Après avoir survécu à un mystérieux double donjon, il acquiert la capacité de progresser seul, gagner des niveaux et devenir capable de faire face aux monstres qui menacent l'humanité.",
    "Solo Leveling Season 2: Arise from the Shadow": "Après avoir découvert le pouvoir de devenir plus fort sans limite, Sung Jinwoo poursuit son ascension tout en cachant ses nouvelles capacités. Les guildes et les chasseurs de rang supérieur commencent à comprendre que le monde des donjons est bien plus dangereux qu'il n'y paraît.",
    "Tomb Raider King": "Seojoon, un chasseur de reliques, revient dans le passé après avoir été trahi pour une antique tombe mystérieuse. Armé de ses souvenirs de l'avenir, il décide de trouver les reliques les plus puissantes avant ses rivaux et de devenir le roi des tombeaux.",
    "Attack on Titan": "Humanity survit retranchée derrière trois immenses murs après avoir été décimée par des Titans mangeurs d'hommes. Eren, Mikasa et Armin rejoignent l'armée pour reprendre leur monde et découvrent peu à peu l'origine des Titans et les secrets cachés derrière les murs.",
    "Demon Slayer": "Après le massacre de sa famille par un démon, Tanjiro Kamado entreprend un voyage périlleux pour guérir sa soeur Nezuko, elle aussi transformée en démon. Il rejoint les Pourfendeurs de démons et affronte les créatures qui menacent les humains.",
    "Jujutsu Kaisen": "Yuji Itadori avale un objet maudit pour sauver ses camarades et devient l'hôte de Sukuna, une puissante entité maléfique. Pour éviter son exécution, il apprend la sorcellerie avec d'autres élèves et combat les fléaux nés des émotions négatives.",
    "Chainsaw Man": "Denji, un jeune traqué par les dettes, fusionne avec son démon chien Pochita et devient Chainsaw Man. Recruté pour chasser les démons, il découvre le monde dangereux des agents publics tout en cherchant une vie plus simple.",
    "Naruto": "Naruto Uzumaki est un jeune ninja rejeté par son village, qui porte en lui le démon renard Kurama. Malgré les railleries, il vise le titre de Hokage tout en apprenant à maîtriser ses pouvoirs et à protéger ses amis.",
    "Bleach": "Ichigo Kurosaki acquiert les pouvoirs de Shinigami de Rukia Kuchiki et doit guider les âmes vers l'au-delà tout en chassant les Hollows. Une mission sauvetage le mène au cœur du monde des Shinigami.",
    "One Punch Man": "Saitama est devenu si puissant qu'il gagne tous ses combats en un seul coup, ce qui le plonge dans l'ennui. Il cherche un adversaire à sa mesure tout en intégrant l'association des héros.",
    "Mob Psycho 100": "Shigeo Kageyama, surnommé Mob, est un adolescent extrêmement puissant mais discret. Sous le coaching de l'escroc Reigen, il apprend à contrôler son énergie psychique et à affronter ses émotions.",
    "Hunter x Hunter": "Gon Freecss quitte son île pour devenir Hunter et retrouver son père, lui aussi membre de cette organisation d'élite. Accompagné de nouveaux amis, il traverse des épreuves où le courage et l'intelligence sont essentiels.",
    "My Hero Academia": "Dans un monde où presque tout le monde possède un Alter, Izuku Midoriya hérite du pouvoir du célèbre All Might malgré son manque initial. Il entre à l'académie des héros pour apprendre à sauver autrui.",
    "Fullmetal Alchemist: Brotherhood": "Edward et Alphonse Elric utilisent l'alchimie pour tenter de ramener leur mère, mais provoquent une catastrophe qui coûte à Ed un bras et une jambe, et à Al son corps. Leur quête de la pierre philosophale les entraîne vers une conspiration nationale.",
    "Death Note": "Light Yagami trouve un carnet permettant de tuer toute personne dont il connaît le nom. Convaincu de pouvoir bâtir un monde parfait, il affronte le détective L dans une lutte mentale où chacun cherche à découvrir l'identité de l'autre.",
    "Tokyo Ghoul": "Ken Kaneki devient mi-humain mi-goule après une rencontre mortelle. Il tente de survivre dans un monde partagé par les goules et les humains tout en faisant face à sa nouvelle nature.",
    "Dragon Ball": "Son Goku, un jeune enfant doté d'une force extraordinaire, entreprend avec Bulma la recherche des Dragon Balls. Leur voyage le conduit à découvrir d'autres mondes et de puissants combattants.",
    "One Piece": "Monkey D. Luffy quitte son village pour devenir roi des pirates. Avec son équipage du Chapeau de paille, il parcourt les mers à la recherche du trésor légendaire, le One Piece, tout en défendant ses amis.",
}


POPULAR_ANIME_TO_ADD = [
    ("One Piece", "Action, Adventure, Comedy, Fantasy, Shounen", 0, 1999, 8.9),
    ("#Zombie Sagashitemasu", "Comedy, Fantasy, Horror, Supernatural", 12, 2026, 7.5),
    ("29-Sai Dokushin Chuuken Boukensha no Nichijou", "Adventure, Fantasy, Slice of Life", 12, 2026, 7.5),
    ("A Certain Dark Item", "Action, Fantasy, Mystery", 12, 2026, 7.5),
    ("A Tale of the Secret Saint", "Fantasy, Romance, Adventure", 12, 2026, 7.5),
    ("Aishiteru Game wo Owarasetai", "Comedy, Romance, School", 12, 2026, 7.5),
    ("Akane Banashi", "Comedy, Drama, Shounen", 12, 2026, 7.5),
    ("Akuyaku Reijou wa Ringoku no Outaishi ni Dekiai Sareru", "Fantasy, Romance", 12, 2026, 7.5),
    ("Always a Catch!", "Comedy, Romance, Sports", 12, 2026, 7.5),
    ("Arne no Jikenbo", "Mystery, Supernatural, Thriller", 12, 2026, 7.5),
    ("Awajima Hyakkei", "Drama, Slice of Life", 12, 2026, 7.5),
    ("Black Torch", "Action, Fantasy, Supernatural", 12, 2026, 7.5),
    ("Botan Kamiina Fully Blossoms When Drunk", "Comedy, Romance", 12, 2026, 7.5),
    ("Chainsmoker Cat", "Comedy, Fantasy", 12, 2026, 7.5),
    ("Champignon Witch", "Fantasy, Adventure, Mystery", 12, 2026, 7.5),
    ("Chii Fuyo", "Drama, Romance, Slice of Life", 12, 2026, 7.5),
    ("Chou Kaguya-hime!", "Drama, Romance, Music", 12, 2026, 7.5),
    ("Choujun! Choujou Senpai", "Comedy, School, Slice of Life", 12, 2026, 7.5),
    ("Cyberpunk: Edgerunners 2", "Action, Drama, Sci-Fi", 10, 2026, 8.6),
    ("Dandelion", "Drama, Fantasy", 12, 2026, 7.5),
    ("Dark Machine", "Action, Mecha, Sci-Fi", 12, 2026, 7.5),
    ("DARK MOON", "Fantasy, Romance, Supernatural", 12, 2026, 7.5),
    ("Darwin's Incident", "Action, Drama, Sci-Fi", 12, 2026, 7.5),
    ("Dead Account", "Action, Comedy, Supernatural", 12, 2026, 7.5),
    ("Doumo, Sukina Hito ni Horegusuri wo Irai Sareta Majo Desu", "Fantasy, Romance, Comedy", 12, 2026, 7.5),
    ("Dreamland", "Adventure, Fantasy, Romance", 12, 2026, 7.5),
    ("Eris no Seihai", "Fantasy, Mystery", 12, 2026, 7.5),
    ("Even Though I'm a Super Timid Noble Girl, I Accepted the Bet From My Cunning Fiance", "Comedy, Fantasy, Romance", 12, 2026, 7.5),
    ("False Memory", "Drama, Mystery, Thriller", 12, 2026, 7.5),
    ("Solo Leveling", "Action, Adventure, Fantasy", 12, 2024, 8.3),
    ("Solo Leveling Season 2: Arise from the Shadow", "Action, Adventure, Fantasy", 13, 2025, 8.8),
    ("Tomb Raider King", "Action, Adventure, Fantasy, Manhwa", 12, 2026, 8.2),
    ("Tower of God", "Action, Adventure, Fantasy", 13, 2020, 7.5),
    ("The God of High School", "Action, Martial Arts, Supernatural", 13, 2020, 7.0),
    ("The Beginning After the End", "Action, Adventure, Fantasy", 12, 2025, 8.1),
    ("Omniscient Reader's Viewpoint", "Action, Adventure, Fantasy", 12, 2025, 8.4),
    ("Noblesse", "Action, Supernatural, Vampire", 13, 2020, 7.0),
    ("Eleceed", "Action, Comedy, Supernatural", 12, 2026, 8.3),
    ("Lookism", "Action, Drama, School", 8, 2022, 7.5),
    ("True Beauty", "Comedy, Drama, Romance, Manhwa", 0, 2018, 8.4),
    ("The Boxer", "Action, Drama, Sports, Manhwa", 0, 2019, 9.0),
    ("The Breaker", "Action, Martial Arts, Manhwa", 0, 2007, 8.5),
    ("The Breaker: New Waves", "Action, Martial Arts, Manhwa", 0, 2010, 8.2),
    ("Veritas", "Action, Fantasy, Martial Arts, Manhwa", 0, 2005, 8.2),
    ("The Greatest Estate Developer", "Comedy, Fantasy, Isekai, Manhwa", 0, 2021, 8.7),
    ("Return of the Mount Hua Sect", "Action, Comedy, Martial Arts, Manhwa", 0, 2021, 8.8),
    ("Nano Machine", "Action, Fantasy, Martial Arts, Sci-Fi, Manhwa", 0, 2020, 8.6),
    ("Second Life Ranker", "Action, Adventure, Fantasy, Manhwa", 0, 2019, 8.3),
    ("Second Life Ranker: Throne of the Tower", "Action, Adventure, Fantasy, Manhwa", 0, 2023, 8.1),
    ("Taming Master", "Action, Adventure, Fantasy, Game, Manhwa", 0, 2019, 8.1),
    ("Murim Login", "Action, Fantasy, Martial Arts, Game, Manhwa", 0, 2020, 8.4),
    ("SSS-Class Revival Hunter", "Action, Fantasy, Isekai, Manhwa", 0, 2019, 8.7),
    ("SSS-Class Suicide Hunter", "Action, Fantasy, Isekai, Manhwa", 0, 2019, 8.6),
    ("Omniscient Reader", "Action, Adventure, Fantasy, Manhwa", 0, 2018, 9.0),
    ("The Beginning After the End", "Action, Adventure, Fantasy, Isekai, Manhwa", 0, 2018, 8.6),
    ("Solo Leveling: Ragnarok", "Action, Adventure, Fantasy, Manhwa", 0, 2024, 8.6),
    ("Leveling with the Gods", "Action, Adventure, Fantasy, Manhwa", 0, 2021, 8.4),
    ("Ranker Who Lives a Second Time", "Action, Adventure, Fantasy, Manhwa", 0, 2017, 8.5),
    ("A Returner's Magic Should Be Special", "Action, Fantasy, Isekai, Manhwa", 0, 2018, 8.4),
    ("The Novel's Extra", "Action, Fantasy, Isekai, Manhwa", 0, 2019, 8.3),
    ("The Regressed Demon Lord is Kind", "Action, Comedy, Fantasy, Manhwa", 0, 2021, 8.2),
    ("Pick Me Up", "Action, Fantasy, Game, Manhwa", 0, 2021, 8.7),
    ("Kill the Hero", "Action, Fantasy, Game, Manhwa", 0, 2019, 8.4),
    ("The World After the Fall", "Action, Adventure, Fantasy, Manhwa", 0, 2020, 8.5),
    ("The S-Classes That I Raised", "Fantasy, Isekai, Supernatural, Manhwa", 0, 2021, 8.6),
    ("My Daughter Is a Zombie", "Comedy, Drama, Horror, Manhwa", 0, 2012, 8.5),
    ("Overgeared", "Action, Adventure, Fantasy, Game, Manhwa", 0, 2020, 8.8),
    ("Damn Reincarnation", "Action, Adventure, Fantasy, Manhwa", 0, 2022, 8.7),
    ("Player Who Returned 10,000 Years Later", "Action, Fantasy, Adventure, Manhwa", 0, 2019, 8.5),
    ("The Legendary Moonlight Sculptor", "Action, Adventure, Fantasy, Game, Manhwa", 0, 2015, 8.8),
    ("Hardcore Leveling Warrior", "Action, Adventure, Fantasy, Game, Manhwa", 0, 2016, 8.7),
    ("The Gamer", "Action, Fantasy, Game, School, Manhwa", 0, 2013, 8.6),
    ("Tower of God", "Action, Adventure, Fantasy, Manhwa", 13, 2010, 8.6),
    ("God of High School", "Action, Comedy, Martial Arts, Supernatural, Manhwa", 0, 2011, 8.6),
    ("Noblesse", "Action, Drama, Supernatural, Vampire, Manhwa", 13, 2007, 8.2),
    ("Eleceed", "Action, Comedy, Supernatural, Manhwa", 0, 2018, 8.8),
    ("Wind Breaker", "Action, Drama, Sports, Manhwa", 0, 2013, 8.7),
    ("Weak Hero", "Action, Drama, School, Manhwa", 0, 2018, 8.9),
    ("Study Group", "Action, Comedy, School, Manhwa", 0, 2019, 8.7),
    ("Teenage Mercenary", "Action, Drama, Military, Manhwa", 0, 2020, 8.7),
    ("Mercenary Enrollment", "Action, Drama, Military, School, Manhwa", 0, 2020, 8.8),
    ("Lookism", "Action, Drama, School, Manhwa", 0, 2014, 8.6),
    ("Manager Kim", "Action, Drama, Thriller, Manhwa", 0, 2022, 8.8),
    ("Reality Quest", "Action, Drama, Game, School, Manhwa", 0, 2021, 8.6),
    ("QUESTISM", "Action, Drama, Game, School, Manhwa", 0, 2021, 8.4),
    ("Viral Hit", "Action, Comedy, Drama, Sports, Manhwa", 0, 2019, 8.5),
    ("How to Fight", "Action, Comedy, Drama, School, Manhwa", 0, 2019, 8.5),
    ("The Girl Downstairs", "Drama, Romance, School, Manhwa", 0, 2018, 8.2),
    ("Secret Class", "Comedy, Drama, Romance, Mature, Manhwa", 0, 2018, 8.1),
    ("My Life as a Loser", "Drama, Romance, School, Manhwa", 0, 2018, 8.2),
    ("A Stepmother's Märchen", "Drama, Fantasy, Romance, Manhwa", 0, 2019, 8.7),
    ("The Remarried Empress", "Drama, Fantasy, Romance, Manhwa", 0, 2018, 8.8),
    ("Who Made Me a Princess", "Drama, Fantasy, Romance, Isekai, Manhwa", 0, 2017, 8.8),
    ("I Shall Master this Family", "Drama, Fantasy, Romance, Manhwa", 0, 2021, 8.4),
    ("Survive as the Hero's Wife", "Drama, Fantasy, Romance, Isekai, Manhwa", 0, 2017, 8.3),
    ("Doctor Elise: The Royal Lady with the Lamp", "Drama, Fantasy, Romance, Manhwa", 0, 2017, 8.5),
    ("The Villainess Lives Twice", "Drama, Fantasy, Romance, Manhwa", 0, 2019, 8.4),
    ("Death Is the Only Ending for the Villainess", "Drama, Fantasy, Romance, Manhwa", 0, 2019, 8.7),
    ("The Abandoned Empress", "Drama, Fantasy, Romance, Manhwa", 0, 2015, 8.5),
    ("Villainess Level 99", "Comedy, Fantasy, Romance, Isekai, Manhwa", 0, 2021, 8.2),
    ("Beware of the Villainess!", "Comedy, Fantasy, Romance, Manhwa", 0, 2019, 8.6),
    ("Father, I Don't Want This Marriage!", "Drama, Fantasy, Romance, Manhwa", 0, 2020, 8.5),
    ("My In-laws Are Obsessed with Me", "Drama, Fantasy, Romance, Manhwa", 0, 2020, 8.4),
    ("The Villainess Reverses the Hourglass", "Drama, Fantasy, Romance, Manhwa", 0, 2019, 8.7),
    ("It Looks Like I Got Reincarnated in Another World", "Fantasy, Isekai, Romance, Manhwa", 0, 2020, 8.3),
    ("The Moonlight Lady", "Drama, Fantasy, Romance, Manhwa", 0, 2018, 8.2),
    ("I Became the Male Lead's Adopted Daughter", "Drama, Fantasy, Romance, Manhwa", 0, 2020, 8.5),
    ("Into the Light Once Again", "Drama, Fantasy, Romance, Manhwa", 0, 2020, 8.4),
    ("Trash of the Count's Family", "Action, Comedy, Fantasy, Isekai, Manhwa", 0, 2018, 8.9),
    ("Lout of Count's Family", "Action, Comedy, Fantasy, Isekai, Manhwa", 0, 2018, 8.9),
    ("Terminally-Ill Genius Dark Knight", "Action, Fantasy, Manhwa", 0, 2021, 8.4),
    ("The Max Level Hero Has Returned!", "Action, Fantasy, Isekai, Manhwa", 0, 2020, 8.3),
    ("The Divine Twilight", "Action, Fantasy, Martial Arts, Manhwa", 0, 2022, 8.3),
    ("Swordmaster's Youngest Son", "Action, Adventure, Fantasy, Manhwa", 0, 2022, 8.8),
    ("Heavenly Demon Reborn", "Action, Fantasy, Martial Arts, Manhwa", 0, 2021, 8.4),
    ("Heavenly Demon Destroys the Lich King's Armies", "Action, Fantasy, Martial Arts, Manhwa", 0, 2021, 8.3),
    ("Legend of the Northern Blade", "Action, Adventure, Historical, Martial Arts, Manhwa", 0, 2019, 8.9),
    ("Chronicles of Heavenly Demon", "Action, Fantasy, Martial Arts, Manhwa", 0, 2020, 8.7),
    ("Reaper of the Drifting Moon", "Action, Adventure, Fantasy, Martial Arts, Manhwa", 0, 2021, 8.7),
    ("Legendary Moonlight Sculptor", "Action, Adventure, Fantasy, Game, Manhwa", 0, 2015, 8.8),
    ("Debt Collector", "Action, Drama, Thriller, Manhwa", 0, 2018, 8.2),
    ("Bastard", "Horror, Psychological, Thriller, Manhwa", 0, 2014, 8.7),
    ("Sweet Home", "Horror, Psychological, Supernatural, Manhwa", 0, 2017, 8.7),
    ("Shotgun Boy", "Horror, Psychological, Survival, Manhwa", 0, 2019, 8.3),
    ("Pigpen", "Horror, Mystery, Thriller, Manhwa", 0, 2016, 8.4),
    ("Distant Sky", "Horror, Mystery, Psychological, Manhwa", 0, 2014, 8.6),
    ("Dark House", "Horror, Mystery, Thriller, Manhwa", 0, 2015, 8.3),
    ("The Horizon", "Drama, Psychological, Survival, Manhwa", 0, 2016, 9.1),
    ("Mongrel", "Drama, Psychological, Thriller, Manhwa", 0, 2017, 8.4),
    ("Killing Stalking", "Drama, Psychological, Thriller, Mature, Manhwa", 0, 2016, 7.9),
    ("Annarasumanara", "Drama, Fantasy, Psychological, Manhwa", 0, 2010, 8.6),
    ("Orange Marmalade", "Drama, Romance, Vampire, Manhwa", 0, 2011, 8.2),
    ("Winter Woods", "Drama, Fantasy, Romance, Manhwa", 0, 2016, 8.3),
    ("Hooked", "Drama, Romance, Psychological, Manhwa", 0, 2018, 8.4),
    ("What Does the Fox Say?", "Drama, Romance, Mature, Manhwa", 0, 2015, 8.1),
    ("Demon Slayer: Hashira Training Arc", "Action, Fantasy, Supernatural", 8, 2024, 8.5),
    ("Frieren: Beyond Journey's End", "Adventure, Drama, Fantasy", 28, 2023, 9.3),
    ("Kaiju No. 8", "Action, Sci-Fi, Monsters", 12, 2024, 8.1),
    ("Mashle: Magic and Muscles", "Action, Comedy, Fantasy, Magic", 12, 2023, 7.6),
    ("Mashle: Magic and Muscles - The Divine Visionary Candidate Exam Arc", "Action, Comedy, Fantasy, Magic", 12, 2024, 7.6),
    ("Hell's Paradise", "Action, Adventure, Supernatural", 13, 2023, 8.1),
    ("Vinland Saga", "Action, Adventure, Drama, Historical", 24, 2019, 8.7),
    ("Vinland Saga Season 2", "Action, Adventure, Drama, Historical", 24, 2023, 8.8),
    ("Shangri-La Frontier", "Action, Adventure, Fantasy, Game", 25, 2023, 8.1),
    ("The Eminence in Shadow", "Action, Comedy, Fantasy, Isekai", 20, 2022, 8.1),
    ("Re:Zero", "Drama, Fantasy, Isekai, Psychological", 25, 2016, 8.2),
    ("Overlord", "Action, Adventure, Fantasy, Isekai", 13, 2015, 7.9),
    ("Mushoku Tensei: Jobless Reincarnation", "Drama, Fantasy, Isekai", 23, 2021, 8.3),
    ("That Time I Got Reincarnated as a Slime", "Action, Comedy, Fantasy, Isekai", 24, 2018, 8.1),
    ("The Apothecary Diaries", "Drama, Historical, Mystery", 24, 2023, 8.8),
    ("Blue Lock", "Action, Sports, Shounen", 24, 2022, 8.1),
    ("Haikyuu!!", "Comedy, Drama, Sports", 25, 2014, 8.4),
    ("SPY x FAMILY", "Action, Comedy, Family", 12, 2022, 8.5),
    ("Delicious in Dungeon", "Adventure, Comedy, Fantasy", 24, 2024, 8.6),
    ("Zom 100: Bucket List of the Dead", "Action, Comedy, Horror, Zombies", 12, 2023, 7.6),
    ("Suzume", "Adventure, Fantasy, Romance", 1, 2022, 8.2),
    ("Your Name.", "Drama, Romance, Supernatural", 1, 2016, 8.8),
    ("Weathering With You", "Drama, Fantasy, Romance", 1, 2019, 7.7),
    ("Dandadan", "Action, Comedy, Supernatural, Romance", 12, 2024, 8.4),
    ("Pluto", "Drama, Mystery, Sci-Fi", 8, 2023, 8.3),
    ("Cyberpunk: Edgerunners", "Action, Drama, Sci-Fi", 10, 2022, 8.6),
    ("Monster", "Drama, Mystery, Psychological, Thriller", 74, 2004, 8.9),
    ("Steins;Gate", "Sci-Fi, Suspense, Psychological", 24, 2011, 9.0),
    ("Cowboy Bebop", "Action, Sci-Fi, Space", 26, 1998, 8.8),
    ("Code Geass", "Action, Drama, Mecha, Sci-Fi", 25, 2006, 8.7),
    ("Attack on Titan Final Season", "Action, Drama, Fantasy", 16, 2020, 8.8),
    ("Tokyo Revengers", "Action, Drama, Supernatural", 24, 2021, 7.8),
    ("Dr. Stone", "Adventure, Comedy, Sci-Fi", 24, 2019, 8.3),
    ("Blue Exorcist", "Action, Fantasy, Supernatural", 25, 2011, 7.4),
    ("Black Clover", "Action, Comedy, Fantasy", 170, 2017, 8.1),
    ("Jujutsu Kaisen Season 2", "Action, Fantasy, Supernatural", 23, 2023, 8.9),
    ("Attack on Titan Season 2", "Action, Drama, Fantasy", 12, 2017, 8.5),
    ("Demon Slayer Season 2", "Action, Fantasy, Supernatural", 18, 2021, 8.6),
    ("My Hero Academia Season 2", "Action, School, Superheroes", 25, 2017, 8.0),
    ("One Punch Man Season 2", "Action, Comedy, Supernatural", 12, 2019, 7.6),
    ("Mob Psycho 100 II", "Action, Comedy, Supernatural", 13, 2019, 8.8),
    ("Tokyo Revengers Season 2: Christmas Showdown", "Action, Drama, Supernatural", 13, 2023, 7.7),
    ("The Rising of the Shield Hero Season 2", "Action, Adventure, Fantasy", 13, 2022, 6.9),
    ("Blue Lock Season 2", "Action, Sports, Thriller", 14, 2024, 7.6),
    ("Dr. Stone: Stone Wars", "Adventure, Comedy, Sci-Fi", 11, 2021, 8.1),
    ("Fire Force", "Action, Fantasy, Sci-Fi", 24, 2019, 7.6),
    ("Erased", "Mystery, Psychological, Supernatural", 12, 2016, 8.3),
    ("Parasyte: The Maxim", "Action, Horror, Sci-Fi", 24, 2014, 8.3),
    ("Dororo", "Action, Adventure, Historical", 24, 2019, 8.2),
    ("Great Pretender", "Adventure, Comedy, Drama", 23, 2020, 8.2),
    ("Ranking of Kings", "Adventure, Fantasy, Drama", 23, 2021, 8.5),
    ("Made in Abyss", "Adventure, Drama, Fantasy, Mystery", 13, 2017, 8.5),
    ("Land of the Lustrous", "Action, Drama, Fantasy, Sci-Fi", 12, 2017, 8.4),
    ("86 Eighty-Six", "Action, Drama, Mecha, Sci-Fi", 23, 2021, 8.3),
    ("Vivy: Fluorite Eye's Song", "Action, Music, Sci-Fi", 13, 2021, 8.3),
    ("Odd Taxi", "Drama, Mystery", 13, 2021, 8.6),
    ("Oshi no Ko", "Drama, Music, Supernatural", 11, 2023, 8.7),
    ("The Summer Hikaru Died", "Horror, Mystery, Supernatural", 12, 2025, 8.4),
    ("Witch Hat Atelier", "Adventure, Fantasy, Magic", 12, 2026, 8.5),
    ("The Fragrant Flower Blooms with Dignity", "Romance, School, Slice of Life", 12, 2025, 8.4),
    ("Sakamoto Days", "Action, Comedy, Shounen", 11, 2025, 8.2),
    ("My Hero Academia Vigilantes", "Action, Drama, Superheroes", 13, 2025, 8.1),
    ("Frieren: Beyond Journey's End", "Adventure, Drama, Fantasy", 28, 2023, 9.3),
    ("Kaiju No. 8", "Action, Sci-Fi, Monsters", 12, 2024, 8.2),
    ("Kaiju No. 8 Season 2", "Action, Sci-Fi, Monsters", 11, 2025, 8.1),
    ("Mashle: Magic and Muscles", "Action, Comedy, Fantasy, School", 12, 2023, 7.9),
    ("Mashle: Magic and Muscles Season 2", "Action, Comedy, Fantasy, School", 12, 2024, 8.0),
    ("Wind Breaker", "Action, Drama, School", 13, 2024, 8.0),
    ("Wind Breaker Season 2", "Action, Drama, School", 12, 2025, 8.0),
    ("To Be Hero X", "Action, Comedy, Drama, Superhero", 24, 2025, 8.3),
    ("Gachiakuta", "Action, Fantasy, Sci-Fi, Dark Fantasy", 24, 2025, 8.4),
    ("Lazarus", "Action, Sci-Fi, Thriller", 13, 2025, 8.0),
    ("Clevatess", "Action, Dark Fantasy, Adventure", 12, 2025, 8.1),
    ("Secrets of the Silent Witch", "Fantasy, Romance, School", 12, 2025, 8.2),
    ("Witch Watch", "Comedy, Fantasy, Romance, Supernatural", 25, 2025, 8.1),
    ("The Shiunji Family Children", "Comedy, Romance, Drama", 12, 2025, 7.7),
    ("Can a Boy-Girl Friendship Survive?", "Comedy, Romance, School", 12, 2025, 7.4),
    ("The Too-Perfect Saint: Tossed Aside by My Fiancé", "Fantasy, Romance, Isekai", 12, 2025, 7.8),
    ("Takopi's Original Sin", "Drama, Psychological, Sci-Fi", 6, 2025, 8.7),
    ("The Case Study of Vanitas Season 2", "Fantasy, Mystery, Supernatural, Vampire", 12, 2022, 8.2),
    ("Dorohedoro", "Action, Fantasy, Horror, Dark Comedy", 12, 2020, 8.1),
    ("Beastars", "Drama, Psychological, School, Slice of Life", 12, 2019, 7.8),
    ("Hell's Paradise: Jigokuraku", "Action, Adventure, Fantasy, Dark Fantasy", 13, 2023, 8.0),
    ("Hell's Paradise Season 2", "Action, Adventure, Fantasy, Dark Fantasy", 13, 2026, 8.2),
    ("Dead Mount Death Play", "Action, Fantasy, Mystery, Supernatural", 12, 2023, 7.3),
    ("Undead Unluck", "Action, Comedy, Fantasy, Supernatural", 24, 2023, 7.8),
    ("Undead Unluck Season 2", "Action, Comedy, Fantasy, Supernatural", 13, 2025, 8.0),
    ("The Elusive Samurai", "Action, Adventure, Historical, Comedy", 12, 2024, 8.0),
    ("Ninja Kamui", "Action, Drama, Sci-Fi", 13, 2024, 7.2),
    ("Blue Box", "Romance, Sports, School, Slice of Life", 25, 2024, 8.3),
    ("Medalist", "Drama, Sports, School", 13, 2025, 8.4),
    ("Orb: On the Movements of the Earth", "Drama, Historical, Mystery", 25, 2024, 8.6),
    ("Sanda", "Action, Fantasy, Mystery, Comedy", 12, 2025, 8.0),
    ("Ron Kamonohashi's Forbidden Deductions", "Mystery, Comedy, Detective", 13, 2023, 7.7),
    ("Ron Kamonohashi Season 2", "Mystery, Comedy, Detective", 13, 2024, 7.9),
    ("Tales of Wedding Rings", "Fantasy, Romance, Adventure", 12, 2024, 6.7),
    ("Chained Soldier", "Action, Fantasy, Supernatural", 12, 2024, 6.8),
    ("Chained Soldier Season 2", "Action, Fantasy, Supernatural", 12, 2026, 7.0),
    ("The Water Magician", "Adventure, Fantasy, Isekai", 12, 2025, 7.4),
    ("The New Gate", "Action, Fantasy, Isekai, Game", 12, 2024, 7.0),
    ("Why Does Nobody Remember Me in This World?", "Action, Fantasy, Isekai", 12, 2024, 7.1),
    ("The Unwanted Undead Adventurer", "Action, Adventure, Fantasy", 12, 2024, 7.4),
    ("Failure Frame", "Action, Fantasy, Isekai", 12, 2024, 6.7),
    ("Goodbye, Dragon Life", "Fantasy, Romance, Isekai", 12, 2024, 6.7),
    ("The Strongest Magician in the Demon Lord's Army", "Action, Fantasy, Comedy, Isekai", 12, 2024, 6.8),
    ("A Terrified Teacher at Ghoul School!", "Comedy, Fantasy, School, Supernatural", 24, 2024, 7.2),
]

HENTAI_TO_ADD = [
    ("Bible Black", "Hentai, Mystery, Supernatural", 6, 2000, 7.4),
    ("La Blue Girl", "Hentai, Action, Fantasy, Supernatural", 4, 1992, 6.9),
    ("Angel Blade", "Hentai, Action, Sci-Fi", 3, 2001, 7.0),
    ("Cream Lemon", "Hentai, Anthology, Romance", 8, 1984, 7.2),
    ("Cool Devices", "Hentai, Anthology, Sci-Fi", 11, 1995, 7.1),
    ("Taimanin Asagi", "Hentai, Action, Fantasy", 5, 2007, 7.0),
    ("Viper GTS", "Hentai, Sci-Fi, Action", 3, 2002, 7.3),
    ("Dark Chapel", "Hentai, Supernatural, Horror", 3, 2003, 6.8),
    ("Utsukushii Hime", "Hentai, Fantasy, Romance", 2, 2002, 6.7),
    ("Mezzo Forte", "Hentai, Action, Comedy", 2, 2000, 7.2),
    ("Kite Liberator", "Hentai, Action, Sci-Fi", 1, 2008, 7.4),
    ("Words Worth", "Hentai, Fantasy, Adventure", 5, 1999, 7.1),
    ("Demonion: Gaiden", "Hentai, Fantasy, Action", 3, 2014, 6.8),
    ("Princess 69", "Hentai, Fantasy, Comedy", 3, 2004, 6.7),
    ("Twin Angels", "Hentai, Romance, Comedy", 2, 2005, 6.8),
    ("Bondage Mansion", "Hentai, Horror, Mystery", 3, 2005, 6.6),
    ("Aki Sora", "Hentai, Drama, Romance", 3, 2009, 7.0),
    ("Yosuga no Sora", "Hentai, Drama, Romance", 3, 2010, 7.1),
    ("Futari Ecchi", "Hentai, Comedy, Romance", 4, 2014, 7.3),
    ("Harem Time: The Animation", "Hentai, Comedy, Romance", 4, 2017, 6.9),
    ("Resort Boin", "Hentai, Comedy, Romance", 3, 2007, 7.0),
    ("Vanilla", "Hentai, Romance, Drama", 2, 2003, 6.7),
    ("Immoral Sisters", "Hentai, Drama, Romance", 2, 2005, 6.8),
    ("Sexfriend", "Hentai, Drama, Romance", 3, 2006, 7.1),
    ("Mugen Kairou", "Hentai, Fantasy, Drama", 2, 2008, 6.7),
    ("Night Shift Nurses", "Hentai, Drama, Hospital", 4, 2000, 7.0),
    ("Discipline", "Hentai, Drama, School", 6, 2003, 7.4),
    ("G-Taste", "Hentai, Anthology, Romance", 7, 2001, 6.9),
    ("Innocent Blue", "Hentai, Romance, Drama", 3, 2009, 7.0),
    ("Tsuma Tsuma", "Hentai, Romance, Drama", 2, 2004, 6.8),
]


def seed_hentai():
    for title, genres, episodes, year, rating in HENTAI_TO_ADD:
        if db.execute("SELECT 1 FROM unavailable_anime_titles WHERE title = ? LIMIT 1", title):
            continue
        if db.execute("SELECT id FROM anime WHERE lower(title) = ? LIMIT 1", title.lower()):
            continue
        db.execute(
            """
            INSERT INTO anime
            (id, title, genre, episodes, release_year, rating, website_1, website_2, website_3,
             crunchyroll_url, type, description)
            VALUES ((SELECT COALESCE(MAX(id), 0) + 1 FROM anime),
                    ?, ?, ?, ?, ?, '', '', 'https://aniverse.fr/', '', 'Hentai', '')
            """,
            title, genres, episodes, year, rating,
        )


def seed_popular_anime():
    """Add an always-available set of popular anime and manhwa adaptations."""
    for title, genres, episodes, year, rating in POPULAR_ANIME_TO_ADD:
        if db.execute("SELECT 1 FROM unavailable_anime_titles WHERE title = ? LIMIT 1", title):
            continue
        existing = db.execute("SELECT id FROM anime WHERE title = ? LIMIT 1", title)
        if existing:
            if "Manhwa" in genres:
                existing_genres = {
                    genre.strip()
                    for genre in (existing[0].get("genre") or "").split(",")
                    if genre.strip()
                }
                for genre in genres.split(","):
                    existing_genres.add(genre.strip())
                db.execute(
                    "UPDATE anime SET genre = ?, type = 'Manhwa' WHERE id = ?",
                    ", ".join(sorted(existing_genres, key=str.lower)),
                    existing[0]["id"],
                )
            continue
        search_url = f"https://www.crunchyroll.com/search?q={requests.utils.quote(title)}"
        try:
            db.execute(
                """
                INSERT INTO anime
                (id, title, genre, episodes, release_year, rating, website_1, website_2, website_3,
                 crunchyroll_url, type, description)
                VALUES ((SELECT COALESCE(MAX(id), 0) + 1 FROM anime),
                        ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '')
                """,
                title,
                genres,
                episodes,
                year,
                rating,
                f"https://anime-sama.tv/catalogue/{requests.utils.quote(title.lower().replace(' ', '-'))}/",
                f"https://franime.fr/anime/{requests.utils.quote(title.lower().replace(' ', '-'))}",
                "https://aniverse.fr/",
                search_url,
                "Manhwa" if "Manhwa" in genres else "TV",
            )
        except Exception as exc:
            print(f"Could not seed {title}: {exc}")


def ensure_anime_ids():
    """Repair popular entries created without a SQLite-compatible numeric ID."""
    rows = db.execute("SELECT rowid FROM anime WHERE id IS NULL ORDER BY rowid")
    next_id = db.execute("SELECT COALESCE(MAX(id), 0) + 1 FROM anime")[0][
        "COALESCE(MAX(id), 0) + 1"
    ]
    for row in rows:
        db.execute("UPDATE anime SET id = ? WHERE rowid = ?", next_id, row["rowid"])
        next_id += 1

# ---- Fan arts / edits uploads ----
UPLOAD_FOLDER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "uploads")
app.config["UPLOAD_FOLDER"] = UPLOAD_FOLDER
# Limit each request, including uploaded files, to 100 MB.
app.config["MAX_CONTENT_LENGTH"] = 100 * 1024 * 1024
os.makedirs(UPLOAD_FOLDER, exist_ok=True)
db.execute("""
    CREATE TABLE IF NOT EXISTS shared_wallpapers (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        filename TEXT NOT NULL UNIQUE,
        title TEXT NOT NULL,
        uploader_id INTEGER,
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP
    )
""")
# Make previously uploaded account wallpapers available in the shared gallery.
for saved_wallpaper in db.execute(
    "SELECT DISTINCT wallpaper FROM users WHERE wallpaper IS NOT NULL AND wallpaper != ''"
):
    saved_name = saved_wallpaper["wallpaper"]
    if (os.path.basename(saved_name) == saved_name and allowed_file(saved_name)
            and os.path.isfile(os.path.join(UPLOAD_FOLDER, saved_name))):
        db.execute(
            "INSERT OR IGNORE INTO shared_wallpapers (filename, title) VALUES (?, ?)",
            saved_name, saved_name,
        )


@app.errorhandler(413)
def request_too_large(_error):
    """Show a useful message when a request exceeds the upload limit."""
    is_english = session.get("language") == "en"
    message = (
        "The upload is too large. Please choose a file smaller than 100 MB."
        if is_english
        else "Le fichier est trop volumineux. Choisissez un fichier de moins de 100 Mo."
    )
    return f"<!doctype html><html lang={'en' if is_english else 'fr'}><meta charset='utf-8'><title>413</title><body><h1>413</h1><p>{message}</p><a href='/account'>Retour / Back</a></body></html>", 413




# Make sure the fanarts table exists (created once, ignored afterwards)
try:
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS fanarts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            title TEXT NOT NULL,
            description TEXT DEFAULT '',
            filename TEXT NOT NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
except Exception:
    pass

try:
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS fanart_comments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            fanart_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            content TEXT NOT NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
except Exception:
    pass

# Store optional artwork and synopsis metadata, plus threaded anime comments.
try:
    db.execute("ALTER TABLE anime ADD COLUMN image_url TEXT DEFAULT ''")
except Exception:
    pass

with sqlite3.connect(DB_PATH) as connection:
    fanart_comment_columns = {
        row[1] for row in connection.execute("PRAGMA table_info(fanart_comments)")
    }
    if "parent_id" not in fanart_comment_columns:
        connection.execute(
            "ALTER TABLE fanart_comments ADD COLUMN parent_id INTEGER DEFAULT NULL"
        )
try:
    db.execute("ALTER TABLE anime ADD COLUMN description TEXT DEFAULT ''")
except Exception:
    pass

for column, definition in {
    "anilist_id": "INTEGER",
    "title_en": "TEXT DEFAULT ''",
    "synopsis_en": "TEXT DEFAULT ''",
    "anilist_url": "TEXT DEFAULT ''",
    "kitsu_id": "INTEGER",
    "kitsu_url": "TEXT DEFAULT ''",
}.items():
    try:
        db.execute(f"ALTER TABLE anime ADD COLUMN {column} {definition}")
    except Exception:
        pass

ensure_anime_ids()
seed_popular_anime()
seed_hentai()


def has_adult_hentai_access(user):
    try:
        age = int(user.get("age")) if user.get("age") is not None else 18
    except (TypeError, ValueError):
        age = 18
    return age >= 18
try:
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS anime_comments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            anime_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            parent_id INTEGER DEFAULT NULL,
            content TEXT NOT NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
except Exception:
    pass

try:
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS comment_reactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            comment_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            reaction TEXT NOT NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(comment_id, user_id)
        )
        """
    )
except Exception as exc:
    print(f"Could not initialize comment reactions: {exc}")

try:
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS notifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            actor_id INTEGER NOT NULL,
            anime_id INTEGER,
            comment_id INTEGER,
            type TEXT NOT NULL,
            message TEXT NOT NULL,
            read_at DATETIME DEFAULT NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
except Exception as exc:
    print(f"Could not initialize notifications: {exc}")

with sqlite3.connect(DB_PATH) as connection:
    comment_columns = {row[1] for row in connection.execute("PRAGMA table_info(anime_comments)")}
    if "attachment_name" not in comment_columns:
        connection.execute("ALTER TABLE anime_comments ADD COLUMN attachment_name TEXT DEFAULT ''")
    if "attachment_path" not in comment_columns:
        connection.execute("ALTER TABLE anime_comments ADD COLUMN attachment_path TEXT DEFAULT ''")


# Make sure the users table has likes/dislikes columns (added by the
# per-type seeding feature). Runs once at startup.
try:
    db.execute("ALTER TABLE users ADD COLUMN likes TEXT DEFAULT ''")
    db.execute("ALTER TABLE users ADD COLUMN dislikes TEXT DEFAULT ''")
except Exception:
    pass
try:
    db.execute("ALTER TABLE users ADD COLUMN role TEXT DEFAULT 'Kohai'")
except Exception:
    pass
try:
    db.execute("ALTER TABLE users ADD COLUMN banned INTEGER DEFAULT 0")
except Exception:
    pass
try:
    db.execute("ALTER TABLE users ADD COLUMN ban_reason TEXT DEFAULT ''")
except Exception:
    pass
try:
    db.execute("ALTER TABLE users ADD COLUMN birthdate TEXT DEFAULT NULL")
except Exception:
    pass
try:
    with sqlite3.connect(DB_PATH) as connection:
        columns = {row[1] for row in connection.execute("PRAGMA table_info(users)")}
        if "role" not in columns:
            connection.execute("ALTER TABLE users ADD COLUMN role TEXT DEFAULT 'Kohai'")
        if "banned" not in columns:
            connection.execute("ALTER TABLE users ADD COLUMN banned INTEGER DEFAULT 0")
        if "ban_reason" not in columns:
            connection.execute("ALTER TABLE users ADD COLUMN ban_reason TEXT DEFAULT ''")
        if "birthdate" not in columns:
            connection.execute("ALTER TABLE users ADD COLUMN birthdate TEXT DEFAULT NULL")
        connection.execute(
            "UPDATE users SET role = 'Kohai' WHERE role IS NULL OR role = '' "
            "OR role NOT IN ('Kohai', 'Senpai', 'Senpai Modo')"
        )
        connection.execute(
            "UPDATE users SET role = 'Senpai Modo' WHERE lower(username) = 'zatoutoune'"
        )
except Exception as exc:
    print(f"Could not initialize user roles: {exc}")

try:
    db.execute("ALTER TABLE users ADD COLUMN avatar TEXT DEFAULT ''")
except Exception:
    pass

db.execute("""
    CREATE TABLE IF NOT EXISTS friendships (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        requester_id INTEGER NOT NULL,
        receiver_id INTEGER NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending',
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(requester_id, receiver_id)
    )
""")
db.execute("""
    CREATE TABLE IF NOT EXISTS messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        sender_id INTEGER NOT NULL,
        receiver_id INTEGER NOT NULL,
        content TEXT NOT NULL,
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
        read_at DATETIME
    )
""")

db.execute("DROP TABLE IF EXISTS poll_votes")
db.execute("DROP TABLE IF EXISTS poll_options")
db.execute("DROP TABLE IF EXISTS polls")

db.execute("""
    CREATE TABLE IF NOT EXISTS debates (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        creator_id INTEGER NOT NULL,
        title TEXT NOT NULL,
        description TEXT DEFAULT '',
        language TEXT NOT NULL DEFAULT 'fr',
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP
    )
""")
with sqlite3.connect(DB_PATH) as debate_connection:
    debate_columns = {
        column[1]
        for column in debate_connection.execute("PRAGMA table_info(debates)")
    }
    if "language" not in debate_columns:
        debate_connection.execute(
            "ALTER TABLE debates ADD COLUMN language TEXT NOT NULL DEFAULT 'fr'"
        )
        debate_connection.commit()
db.execute("""
    CREATE TABLE IF NOT EXISTS debate_messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        debate_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        content TEXT NOT NULL,
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP
    )
""")
with sqlite3.connect(DB_PATH) as debate_message_connection:
    debate_message_columns = {
        column[1]
        for column in debate_message_connection.execute("PRAGMA table_info(debate_messages)")
    }
    if "language" not in debate_message_columns:
        debate_message_connection.execute(
            "ALTER TABLE debate_messages ADD COLUMN language TEXT DEFAULT NULL"
        )
        debate_message_connection.commit()
db.execute("""
    CREATE TABLE IF NOT EXISTS debate_translations (
        source_language TEXT NOT NULL,
        target_language TEXT NOT NULL,
        source_text TEXT NOT NULL,
        translated_text TEXT NOT NULL,
        PRIMARY KEY (source_language, target_language, source_text)
    )
""")
db.execute("""
    CREATE TABLE IF NOT EXISTS debate_reports (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        debate_id INTEGER NOT NULL,
        reporter_id INTEGER NOT NULL,
        reason TEXT NOT NULL DEFAULT '',
        resolved INTEGER NOT NULL DEFAULT 0,
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(debate_id, reporter_id)
    )
""")
db.execute("""
    CREATE TABLE IF NOT EXISTS user_reports (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        reported_user_id INTEGER NOT NULL,
        reporter_id INTEGER NOT NULL,
        reason TEXT NOT NULL DEFAULT '',
        resolved INTEGER NOT NULL DEFAULT 0,
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(reported_user_id, reporter_id)
    )
""")

db.execute("""
    CREATE TABLE IF NOT EXISTS anime_claims (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        title TEXT NOT NULL,
        genre TEXT DEFAULT '',
        description TEXT DEFAULT '',
        status TEXT NOT NULL DEFAULT 'pending',
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP
    )
""")

with sqlite3.connect(DB_PATH) as claim_connection:
    claim_columns = {
        column[1]
        for column in claim_connection.execute("PRAGMA table_info(anime_claims)")
    }
for claim_column, claim_type in {
    "episodes": "INTEGER DEFAULT 0",
    "release_year": "INTEGER DEFAULT 0",
    "rating": "REAL DEFAULT 0",
    "image_url": "TEXT DEFAULT ''",
}.items():
    if claim_column not in claim_columns:
        db.execute(f"ALTER TABLE anime_claims ADD COLUMN {claim_column} {claim_type}")


@app.before_request
def sync_theme_from_db():
    """Refresh the session theme from the database on every request.
    The database is the source of truth, so the saved theme follows the
    user's account to any PC they log in from, and stays in sync across
    browsers that are logged in at the same time.
    """
    user_id = session.get("user_id")
    if not user_id:
        return

    now = time.time()
    if now - float(session.get("theme_synced_at", 0)) < 60:
        return

    try:
        user = db.execute("SELECT theme, wallpaper FROM users WHERE id = ?", user_id)
    except Exception:
        return

    if not user:
        return
    user = user[0]

    # --- Sync theme ---
    theme = user.get("theme") or "luffy"
    # "custom" is a special theme (user's own uploaded wallpaper) - keep it
    if (
        theme not in ALLOWED_THEMES
        or (theme in ECCHI_THEMES and not has_adult_hentai_access(user))
    ) and theme != "custom":
        theme = "luffy"
    if session.get("theme") != theme:
        session["theme"] = theme
    session["theme_synced_at"] = now

    # --- Sync custom wallpaper (if present) ---
    wallpaper = user.get("wallpaper") or ""
    # Only restore a safe, non-empty filename that exists on disk
    if wallpaper:
        name = os.path.basename(wallpaper)
        if name and name == wallpaper and allowed_file(name) and os.path.exists(
            os.path.join(app.config["UPLOAD_FOLDER"], name)
        ):
            wallpaper = name
        else:
            wallpaper = ""
        if wallpaper and session.get("wallpaper") != wallpaper:
            session["wallpaper"] = wallpaper
        elif not wallpaper and session.get("wallpaper"):
            session.pop("wallpaper", None)


@app.after_request
def after_request(response):
    """Cache immutable assets while keeping dynamic pages fresh."""
    if request.path.startswith("/static/"):
        response.headers["Cache-Control"] = "public, max-age=604800, immutable"
        response.headers["Expires"] = "604800"
    else:
        response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        response.headers["Pragma"] = "no-cache"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@app.before_request
def reject_banned_user():
    user_id = session.get("user_id")
    if not user_id:
        return None
    user = db.execute(
        "SELECT COALESCE(banned, 0) AS banned, COALESCE(ban_reason, '') AS ban_reason FROM users WHERE id = ?",
        user_id,
    )
    if user and user[0]["banned"]:
        session.clear()
        session["banned_user_id"] = user_id
        session["ban_reason"] = user[0]["ban_reason"]
        return redirect("/banned")
    return None


@app.before_request
def reject_underage_user():
    user_id = session.get("user_id")
    if not user_id:
        return None

    user = db.execute("SELECT age FROM users WHERE id = ?", user_id)
    if not user:
        session.clear()
        return redirect("/login")

    try:
        age = int(user[0].get("age"))
    except (TypeError, ValueError):
        age = 18
    if age < 0:
        session.clear()
        flash("L’âge enregistré sur le compte est invalide.", "danger")
        return redirect("/login")
    return None


@app.route("/banned")
def banned():
    user_id = session.get("banned_user_id")
    user = db.execute(
        "SELECT username, COALESCE(ban_reason, '') AS ban_reason FROM users WHERE id = ? AND COALESCE(banned, 0) = 1",
        user_id,
    ) if user_id else []
    if not user:
        return redirect("/")
    return render_template("banned.html", username=user[0]["username"], reason=user[0]["ban_reason"])


@app.errorhandler(404)
def page_not_found(_error):
    flash("Cette page n’existe pas.", "warning")
    return redirect("/")


@app.route("/")
def index():
    """Show dashboard if logged in, otherwise show the welcome page"""
    if session.get("user_id"):
        user = db.execute("SELECT * FROM users WHERE id = ?", session["user_id"])
        try:
            user_age = int(user[0]["age"]) if user and user[0].get("age") is not None else 18
        except (ValueError, TypeError):
            user_age = 18

        if user_age < 18 or not session.get("mature_themes_enabled"):
            featured = db.execute("SELECT * FROM anime WHERE genre NOT LIKE '%Ecchi%' ORDER BY rating DESC LIMIT 3")
        else:
            featured = db.execute(
                "SELECT * FROM anime WHERE genre NOT LIKE '%Hentai%' "
                "ORDER BY rating DESC LIMIT 3"
            )

        for f in featured:
            if "id" not in f and "anime_id" in f:
                f["id"] = f["anime_id"]
            f["display_title"] = (f.get("title_en") or f.get("title")) if session.get("language") == "en" else f.get("title")
            f["display_genre"] = ", ".join(localize_genres(f.get("genre"), session.get("language", "fr")))

        return render_template("index.html", featured=featured)
    return render_template("welcome.html")


@app.route("/search")
@login_required
def search():
    """Autocomplete search for the catalog search bar."""
    q = request.args.get("q", "").strip()
    if not q or len(q) < 1:
        return app.response_class(
            response=json.dumps([]),
            status=200,
            mimetype="application/json",
        )

    user = db.execute("SELECT age FROM users WHERE id = ?", session["user_id"])
    adult_hentai_access = has_adult_hentai_access(user[0]) if user else False
    cache_key = (adult_hentai_access, anime_search_words(q))
    cached_results = get_cached_anime_search(cache_key)
    if cached_results is not None:
        return app.response_class(
            response=json.dumps(cached_results, ensure_ascii=False),
            status=200,
            mimetype="application/json",
        )

    words = anime_search_words(q).split()
    rows = []
    if words:
        fts_query = " AND ".join(f'"{word}"*' for word in words)
        hentai_clause = "" if adult_hentai_access else " AND (a.genre IS NULL OR lower(a.genre) NOT LIKE '%hentai%')"
        try:
            rows = db.execute(
                "SELECT a.id, a.title, a.image_url FROM anime_search AS s "
                "JOIN anime AS a ON a.id = s.anime_id "
                "WHERE anime_search MATCH ? " + hentai_clause + " "
                "ORDER BY COALESCE(a.rating, 0) DESC, a.title ASC LIMIT 50",
                fts_query,
            )
        except Exception:
            rows = []

    if not rows:
        escaped = anime_search_words(q).replace(" ", "%")
        pattern = f"%{escaped}%"
        hentai_clause = "" if adult_hentai_access else " AND lower(COALESCE(genre, '')) NOT LIKE '%hentai%'"
        rows = db.execute(
            "SELECT id, COALESCE(NULLIF(title_en, ''), title) AS title, image_url FROM anime "
            "WHERE (lower(COALESCE(title, '')) LIKE ? "
            "OR lower(COALESCE(title_en, '')) LIKE ? "
            "OR lower(COALESCE(alternate_titles, '')) LIKE ?)" + hentai_clause + " "
            "ORDER BY COALESCE(rating, 0) DESC, title ASC LIMIT 50",
            pattern, pattern, pattern,
        )
    results = [
        {"id": r["id"], "title": r["title"], "image_url": r.get("image_url") or ""}
        for r in rows
    ]
    cache_anime_search(cache_key, results)
    return app.response_class(
        response=json.dumps(results),
        status=200,
        mimetype="application/json",
    )

@app.route("/welcome")
def welcome():
    """Dedicated welcome route"""
    return render_template("welcome.html")


@app.route("/catalog")
@login_required
def catalog():
    """Display the anime catalog with search, pagination and user tracking states"""
    query = request.args.get("q", "").strip()
    catalog_type = request.args.get("catalog_type", "all").strip().lower()
    if catalog_type not in {"all", "anime", "film", "scans"}:
        catalog_type = "all"
    user = db.execute("SELECT * FROM users WHERE id = ?", session["user_id"])
    if not user:
        return redirect("/logout")

    try:
        user_age = int(user[0]["age"]) if user[0].get("age") is not None else 18
    except (ValueError, TypeError):
        user_age = 18

    if anime_search_words(query) == "ecchi":
        if user_age >= 18:
            session["mature_themes_enabled"] = True
            return redirect("/account")
        flash("Le thème Ecchi est réservé aux comptes majeurs.", "warning")
        session.pop("mature_themes_enabled", None)
        return redirect("/")

    watchlist_str = user[0].get("watchlist", "") or ""
    watchlist_ids = [item.strip() for item in watchlist_str.split(",") if item.strip()]

    watched_str = user[0].get("watched", "") or ""
    watched_ids = [item.strip() for item in watched_str.split(",") if item.strip()]

    # Build the WHERE clause shared by the count and page queries
    conditions = []
    params = []
    if not has_adult_hentai_access(user[0]):
        conditions.append("genre NOT LIKE '%Hentai%'")
    if user_age < 18 or not session.get("mature_themes_enabled"):
        conditions.append("genre NOT LIKE '%Ecchi%'")
    if catalog_type == "anime":
        conditions.append("COALESCE(type, '') NOT IN ('Film', 'Manga', 'Manhwa')")
    elif catalog_type == "film":
        conditions.append("type = 'Film'")
    elif catalog_type == "scans":
        conditions.append("type IN ('Manga', 'Manhwa')")
    age_where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    if query:
        conditions.append("(title LIKE ? OR title_en LIKE ? OR alternate_titles LIKE ? OR genre LIKE ?)")
        params.extend([f"%{query}%", f"%{query}%", f"%{query}%", f"%{query}%"])
    base_where = f"WHERE {' AND '.join(conditions)}" if conditions else ""

    # Available themes (genres) from the age-filtered catalog, so the list
    # stays stable while searching. Keep the available filters aligned with
    # Anime-Sama's current catalogue genre vocabulary.
    supported_genre_keys = {genre_key(genre) for genre in ANIME_SAMA_GENRES}
    available = set()
    for row in db.execute(f"SELECT genre FROM anime {age_where}"):
        for g in (row.get("genre") or "").split(","):
            g = g.strip()
            if g and genre_key(g) in supported_genre_keys:
                available.add(g)
    genres = sorted(available, key=str.lower)

    # How many matches each theme has for the current search
    genre_counts = {}
    for row in db.execute(f"SELECT genre FROM anime {base_where}", *params):
        for g in (row.get("genre") or "").split(","):
            g = g.strip()
            if g:
                genre_counts[g] = genre_counts.get(g, 0) + 1

    # Selected themes (checkboxes) — validated and deduped against the
    # available list; a minor requesting "Ecchi" gets it dropped because
    # Ecchi is never in their available list
    requested = [g.strip() for g in request.args.getlist("genre") if g and g.strip()]
    if requested and "Ecchi" not in requested:
        session.pop("mature_themes_enabled", None)
    selected_genres = [g for g in dict.fromkeys(requested) if g in available]
    if selected_genres:
        # Exact theme match inside the comma-separated genre column:
        # ", Action, " must appear in ", Action, Adventure, ". Combined with AND
        # so that selecting several themes only returns anime that carry ALL of
        # them (e.g. "Action" + "Comedy" -> anime tagged with both).
        conditions.append(
            "(" + " AND ".join(["(', ' || genre || ', ') LIKE ?"] * len(selected_genres)) + ")"
        )
        params.extend([f"%, {g}, %" for g in selected_genres])

        # When filtering by themes but "Ecchi" is NOT one of them, hide any
        # Ecchi-tagged anime so it doesn't sneak in as an "extra" genre. Explicitly
        # selecting Ecchi still shows Ecchi results (the check below is skipped).
        if "Ecchi" not in selected_genres and not session.get("mature_themes_enabled"):
            conditions.append("(genre NOT LIKE '%Ecchi%')")

    where = f"WHERE {' AND '.join(conditions)}" if conditions else ""

    total = db.execute(f"SELECT COUNT(*) AS n FROM anime {where}", *params)[0]["n"]

    per_page = request.args.get("per_page", 24, type=int)
    if per_page not in (12, 24, 48, 96):
        per_page = 24
    total_pages = (total + per_page - 1) // per_page
    if total_pages < 1:
        total_pages = 1

    page = request.args.get("page", 1, type=int)
    if page < 1:
        page = 1
    elif page > total_pages:
        page = total_pages

    offset = (page - 1) * per_page
    animes = db.execute(
        f"""
        SELECT *
        FROM anime {where}
        ORDER BY
            LOWER(TRIM(SUBSTR(genre, 1, CASE WHEN INSTR(genre, ',') > 0 THEN INSTR(genre, ',') - 1 ELSE LENGTH(genre) END))) ASC,
            LOWER(title) ASC
        LIMIT ? OFFSET ?
        """,
        *params, per_page, offset
    )

    for a in animes:
        a["display_genres"] = ", ".join(localize_genres(a.get("genre"), session.get("language", "fr")))
        if session.get("language", "fr") == "en":
            a["display_title"] = a.get("title_en") or a.get("title")
        else:
            a["display_title"] = a.get("title")
        if "id" not in a and "anime_id" in a:
            a["id"] = a["anime_id"]
        if not a.get("image_url"):
            image_url = fetch_source_image(a)
            if image_url:
                db.execute("UPDATE anime SET image_url = ? WHERE id = ?", image_url, a["id"])
                a["image_url"] = image_url

    # Page numbers to display: window of ±2 around current plus first and last,
    # with None marking an ellipsis gap
    window = {1, total_pages}
    for p in range(page - 2, page + 3):
        if 1 <= p <= total_pages:
            window.add(p)
    pagination = []
    previous = 0
    for p in sorted(window):
        if p - previous > 1:
            pagination.append(None)
        pagination.append(p)
        previous = p

    likes, dislikes = _user_ratings()
    likes_set = {str(a) for a in likes}
    dislikes_set = {str(a) for a in dislikes}

    return render_template(
        "catalog.html",
        animes=animes,
        watchlist_ids=watchlist_ids,
        watched_ids=watched_ids,
        query=query,
        catalog_type=catalog_type,
        page=page,
        per_page=per_page,
        total_pages=total_pages,
        total=total,
        pagination=pagination,
        genres=genres,
        selected_genres=selected_genres,
        genre_counts=genre_counts,
        likes=likes_set,
        dislikes=dislikes_set,
        results_heading="Results" if query else "All Anime",
        current_user_role=user[0].get("role") or "Kohai",
    )



@app.route("/like/<int:anime_id>", methods=["POST"])
@login_required
def like(anime_id):
    """Record or toggle a like for an anime and redirect to recommendations."""
    user = db.execute("SELECT likes, dislikes FROM users WHERE id = ?", session["user_id"])
    if not user:
        return redirect("/logout")

    current_likes = user[0].get("likes", "") or ""
    likes_list = [x for x in current_likes.split(",") if x.strip()]
    dislikes_list = [x for x in (user[0].get("dislikes", "") or "").split(",") if x.strip()]

    # Toggle: if already liked, remove the like
    if str(anime_id) in likes_list:
        likes_list.remove(str(anime_id))
        flash("Votre j’aime a été retiré ♥", "success")
    else:
        likes_list.append(str(anime_id))
        flash("Ajouté à vos j’aime ♥", "success")

    # Remove this anime from dislikes if present
    if str(anime_id) in dislikes_list:
        dislikes_list.remove(str(anime_id))

    new_likes = ",".join(likes_list)
    new_dislikes = ",".join(dislikes_list)
    db.execute(
        "UPDATE users SET likes = ?, dislikes = ? WHERE id = ?",
        new_likes, new_dislikes, session["user_id"]
    )
    return redirect("/recom")


@app.route("/dislike/<int:anime_id>", methods=["POST"])
@login_required
def dislike(anime_id):
    """Record or toggle a dislike for an anime and redirect to recommendations."""
    user = db.execute("SELECT likes, dislikes FROM users WHERE id = ?", session["user_id"])
    if not user:
        return redirect("/logout")

    current_dislikes = user[0].get("dislikes", "") or ""
    dislikes_list = [x for x in current_dislikes.split(",") if x.strip()]
    likes_list = [x for x in (user[0].get("likes", "") or "").split(",") if x.strip()]

    # Toggle: if already disliked, remove the dislike
    if str(anime_id) in dislikes_list:
        dislikes_list.remove(str(anime_id))
        flash("Votre dislike a été retiré", "success")
    else:
        dislikes_list.append(str(anime_id))
        flash("Ajouté à vos dislikes", "success")

    # Remove this anime from likes if present
    if str(anime_id) in likes_list:
        likes_list.remove(str(anime_id))

    new_likes = ",".join(likes_list)
    new_dislikes = ",".join(dislikes_list)
    db.execute(
        "UPDATE users SET likes = ?, dislikes = ? WHERE id = ?",
        new_likes, new_dislikes, session["user_id"]
    )
    return redirect("/recom")


def _user_ratings():
    """Fetch the current user's likes and dislikes as clean integer lists."""
    user = db.execute("SELECT likes, dislikes FROM users WHERE id = ?", session["user_id"])
    if not user:
        return [], []
    likes = [int(x) for x in (user[0].get("likes") or "").split(",") if x.strip()]
    dislikes = [int(x) for x in (user[0].get("dislikes") or "").split(",") if x.strip()]

    return likes, dislikes


def _recommendations(limit=30):
    """Return anime recommended for the current user.

    Ranking is weighted by:
      1. Number of anime the user liked whose genres overlap (strongest).
      2. Number of anime the user disliked whose genres overlap (aversion).
      3. Shared genres with the user's already-watched anime.
      4. Shared genres with the user's watchlist.
      5. Overall rating and like/dislike balance.
    """
    user = db.execute("SELECT * FROM users WHERE id = ?", session["user_id"])
    if not user:
        return []
    try:
        user_age = int(user[0]["age"]) if user[0].get("age") is not None else 18
    except (ValueError, TypeError):
        user_age = 18

    likes, dislikes = _user_ratings()

    # Fresh user: return highest-rated, age-appropriate titles.
    if user_age < 18:
        if not likes and not dislikes:
            return db.execute(
                "SELECT * FROM anime WHERE genre NOT LIKE '%Ecchi%' "
                "ORDER BY rating DESC, id LIMIT ?", limit
            )

    # Common genres shared with the anime the user liked/disliked.
    liked_genres = set()
    for aid in likes:
        for row in db.execute("SELECT genre FROM anime WHERE id = ?", aid):
            for g in (row.get("genre") or "").split(","):
                g = g.strip()
                if g:
                    liked_genres.add(g)
    disliked_genres = set()
    for aid in dislikes:
        for row in db.execute("SELECT genre FROM anime WHERE id = ?", aid):
            for g in (row.get("genre") or "").split(","):
                g = g.strip()
                if g:
                    disliked_genres.add(g)

    # Gather watched/watchlist ids for the preference boost.
    watchlist_str = user[0].get("watchlist", "") or ""
    watched_str = user[0].get("watched", "") or ""
    watchlist_ids = {int(x) for x in watchlist_str.split(",") if x.strip()}
    watched_ids = {int(x) for x in watched_str.split(",") if x.strip()}

    scores = {}
    for a in db.execute("SELECT * FROM anime"):
        a_id = a.get("id")
        if a_id in likes or a_id in dislikes:
            continue
        if user_age < 18 and "Ecchi" in str(a.get("genre", "")):
            continue
        if "Hentai" in str(a.get("genre", "")) and not has_adult_hentai_access(user[0]):
            continue
        genres = set(g.strip() for g in (a.get("genre") or "").split(",") if g.strip())

        score = 0.0
        # Genre overlap with liked anime (strongest positive signal)
        for lg in liked_genres:
            if lg in genres:
                score += 3.0
        # Genre overlap with disliked anime (aversion — reduce)
        for dg in disliked_genres:
            if dg in genres:
                score -= 2.0
        # Preference boost from watched/Watchlist
        if a_id in watched_ids:
            score += 1.5
        elif a_id in watchlist_ids:
            score += 0.8
        # Rating contribution and like/dislike balance
        try:
            score += float(a.get("rating") or 0) / 10.0
        except (TypeError, ValueError):
            pass
        score += (a.get("likes") or 0) / 1000.0 - (a.get("dislikes") or 0) / 1000.0

        if score > 0:
            scores[a_id] = score

    ordered = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
    result = []
    for aid, _ in ordered[:limit]:
        rows = db.execute("SELECT * FROM anime WHERE id = ?", aid)
        if rows:
            r = rows[0]
            if "id" not in r and "anime_id" in r:
                r["id"] = r["anime_id"]
            result.append(r)
    return result


@app.route("/recom")
@login_required
def recom():
    """Provide recommendations with user tracking states."""
    user = db.execute("SELECT * FROM users WHERE id = ?", session["user_id"])
    if not user:
        return redirect("/logout")

    try:
        user_age = int(user[0]["age"]) if user[0].get("age") is not None else 18
    except (ValueError, TypeError):
        user_age = 18

    watchlist_str = user[0].get("watchlist", "") or ""
    watchlist_ids = [item.strip() for item in watchlist_str.split(",") if item.strip()]
    watched_str = user[0].get("watched", "") or ""
    watched_ids = [item.strip() for item in watched_str.split(",") if item.strip()]

    recommendations = _recommendations(15)

    # Map id -> like/dislike state for the template
    likes, dislikes = _user_ratings()
    liked_map = {str(a): a in likes for a in likes}
    disliked_map = {str(a): a in dislikes for a in dislikes}

    return render_template(
        "recom.html",
        recommendations=recommendations,
        watchlist_ids=watchlist_ids,
        watched_ids=watched_ids,
        liked_map=liked_map,
        disliked_map=disliked_map,
        user_age=user_age,
    )


@app.route("/fanarts", methods=["GET", "POST"])
@login_required
def fanarts():
    """Show the fan arts / edits gallery and let users upload their own."""
    is_english = session.get("language") == "en"
    if request.method == "POST":
        title = request.form.get("title", "").strip()
        description = request.form.get("description", "").strip()
        file = request.files.get("media") or request.files.get("image")

        if not title:
            flash("Please enter a title for your fan art." if is_english else "Veuillez ajouter un titre à votre fan art.", "danger")
            return redirect("/fanarts")

        if not file or file.filename == "":
            flash("Please choose an image or video to upload." if is_english else "Veuillez choisir une image ou une vidéo à importer.", "danger")
            return redirect("/fanarts")

        if not allowed_file(file.filename):
            flash(
                "Unsupported format. Use PNG, JPG, JPEG, GIF, WEBP, MP4, or WEBM."
                if is_english else "Format non pris en charge. Utilisez PNG, JPG, JPEG, GIF, WEBP, MP4 ou WEBM.",
                "danger",
            )
            return redirect("/fanarts")

        # Save under a unique name so uploads never collide or overwrite each other
        ext = file.filename.rsplit(".", 1)[1].lower()
        filename = f"{uuid.uuid4().hex}.{ext}"
        file.save(os.path.join(app.config["UPLOAD_FOLDER"], filename))

        db.execute(
            "INSERT INTO fanarts (user_id, title, description, filename) VALUES (?, ?, ?, ?)",
            session["user_id"],
            title,
            description,
            filename,
        )
        flash("Your creation has been published!" if is_english else "Votre création a été publiée !", "success")
        return redirect("/fanarts")

    # GET: newest first, joined with the uploader's username
    items = db.execute(
        """
        SELECT fanarts.*, users.username, users.role AS uploader_role, users.avatar AS uploader_avatar
        FROM fanarts
        JOIN users ON fanarts.user_id = users.id
        ORDER BY fanarts.created_at DESC, fanarts.id DESC
        """
    )
    fanart_comments = db.execute(
        """
        SELECT fanart_comments.*, users.username, users.role, users.avatar
        FROM fanart_comments
        JOIN users ON fanart_comments.user_id = users.id
        ORDER BY fanart_comments.created_at ASC, fanart_comments.id ASC
        """
    )
    comments_by_fanart = {}
    replies_by_fanart = {}
    for comment in fanart_comments:
        if comment.get("parent_id"):
            replies_by_fanart.setdefault(comment["fanart_id"], {}).setdefault(
                comment["parent_id"], []
            ).append(comment)
        else:
            comments_by_fanart.setdefault(comment["fanart_id"], []).append(comment)
    for item in items:
        item["comments"] = comments_by_fanart.get(item["id"], [])
        item["replies"] = replies_by_fanart.get(item["id"], {})
    return render_template("fanarts.html", items=items)


@app.route("/fanarts/<int:fanart_id>/comment", methods=["POST"])
@login_required
def add_fanart_comment(fanart_id):
    """Add a comment to a fan art as the currently logged-in user."""
    content = request.form.get("content", "").strip()
    parent_id = request.form.get("parent_id", type=int)
    if not content:
        flash("Veuillez écrire un commentaire.", "danger")
        return redirect("/fanarts")
    if len(content) > 1000:
        flash("Votre commentaire est trop long.", "danger")
        return redirect("/fanarts")
    if not db.execute("SELECT id FROM fanarts WHERE id = ?", fanart_id):
        flash("Fan art introuvable.", "danger")
        return redirect("/fanarts")

    parent = None
    if parent_id:
        parent = db.execute(
            "SELECT id, user_id FROM fanart_comments WHERE id = ? AND fanart_id = ?",
            parent_id,
            fanart_id,
        )
        if not parent:
            flash("Commentaire introuvable.", "danger")
            return redirect("/fanarts")

    db.execute(
        """
        INSERT INTO fanart_comments (fanart_id, user_id, parent_id, content)
        VALUES (?, ?, ?, ?)
        """,
        fanart_id,
        session["user_id"],
        parent_id,
        content,
    )
    if parent and parent[0]["user_id"] != session["user_id"]:
        db.execute(
            """
            INSERT INTO notifications
            (user_id, actor_id, type, message)
            VALUES (?, ?, 'fanart_reply', 'a répondu à votre commentaire sur un fan art.')
            """,
            parent[0]["user_id"],
            session["user_id"],
        )
    flash("Commentaire ajouté.", "success")
    return redirect("/fanarts")


@app.route("/fanarts/<int:fanart_id>/comment/<int:comment_id>/delete", methods=["POST"])
@login_required
def delete_fanart_comment(fanart_id, comment_id):
    comment = db.execute(
        """
        SELECT id, user_id
        FROM fanart_comments
        WHERE id = ? AND fanart_id = ?
        """,
        comment_id,
        fanart_id,
    )
    if not comment:
        flash("Commentaire introuvable.", "danger")
        return redirect("/fanarts")

    current_user = db.execute(
        "SELECT role FROM users WHERE id = ?",
        session["user_id"],
    )
    is_moderator = bool(
        current_user and current_user[0].get("role") == "Senpai Modo"
    )
    if comment[0]["user_id"] != session["user_id"] and not is_moderator:
        flash("Vous ne pouvez supprimer que vos propres messages.", "danger")
        return redirect("/fanarts")

    with sqlite3.connect(DB_PATH) as connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(
            """
            WITH RECURSIVE comment_tree(id) AS (
                SELECT id FROM fanart_comments WHERE id = ?
                UNION ALL
                SELECT children.id
                FROM fanart_comments children
                JOIN comment_tree parent ON children.parent_id = parent.id
            )
            DELETE FROM fanart_comments
            WHERE id IN (SELECT id FROM comment_tree)
            """,
            (comment_id,),
        )
        connection.commit()

    flash("Message supprimé.", "success")
    return redirect("/fanarts")



    for r in recommendations:
        if "id" not in r and "anime_id" in r:
            r["id"] = r["anime_id"]

    return render_template("recom.html", recommendations=recommendations, watchlist_ids=watchlist_ids, watched_ids=watched_ids)


@app.route("/watchlist")
@login_required
def watchlist():
    """Display the user's dedicated Watchlist page"""
    user = db.execute("SELECT * FROM users WHERE id = ?", session["user_id"])
    if not user:
        return redirect("/logout")

    current_user = user[0]

    watchlist_str = current_user.get("watchlist", "") or ""
    watchlist_ids = [item.strip() for item in watchlist_str.split(",") if item.strip()]
    watchlist_animes = []

    if watchlist_ids:
        placeholders = ", ".join(["?"] * len(watchlist_ids))
        watchlist_animes = db.execute(f"SELECT * FROM anime WHERE id IN ({placeholders})", *watchlist_ids)

    for wa in watchlist_animes:
        if "id" not in wa and "anime_id" in wa:
            wa["id"] = wa["anime_id"]
        wa["display_title"] = (wa.get("title_en") or wa.get("title")) if session.get("language") == "en" else wa.get("title")
        wa["display_genre"] = ", ".join(localize_genres(wa.get("genre"), session.get("language", "fr")))

    watched_str = current_user.get("watched", "") or ""
    watched_ids = [item.strip() for item in watched_str.split(",") if item.strip()]

    return render_template("watchlist.html", animes=watchlist_animes, watchlist_ids=watchlist_ids, watched_ids=watched_ids)


@app.route("/anime/<int:anime_id>")
@login_required
def anime_detail(anime_id):
    """Display detailed view and user tracking states for a specific anime"""
    if not anime_id:
        flash("Identifiant d’anime invalide.", "danger")
        return redirect("/catalog")

    user = db.execute("SELECT * FROM users WHERE id = ?", session["user_id"])
    if not user:
        return redirect("/logout")

    try:
        user_age = int(user[0]["age"]) if user[0].get("age") is not None else 18
    except (ValueError, TypeError):
        user_age = 18

    watchlist_str = user[0].get("watchlist", "") or ""
    watchlist_ids = [item.strip() for item in watchlist_str.split(",") if item.strip()]

    watched_str = user[0].get("watched", "") or ""
    watched_ids = [item.strip() for item in watched_str.split(",") if item.strip()]

    rows = db.execute("SELECT * FROM anime WHERE id = ?", anime_id)
    if not rows:
        flash("Anime introuvable.", "danger")
        return redirect("/catalog")

    anime = rows[0]
    if "id" not in anime and "anime_id" in anime:
        anime["id"] = anime["anime_id"]

    fallback_story = FALLBACK_STORIES.get(anime["title"])
    if fallback_story and not anime.get("description"):
        anime["description"] = fallback_story

    if not anime.get("image_url"):
        image_url = fetch_source_image(anime)
        if image_url:
            db.execute("UPDATE anime SET image_url = ? WHERE id = ?", image_url, anime_id)
            anime["image_url"] = image_url

    language = session.get("language", "fr")
    anime["display_title"] = (
        (anime.get("title_en") or anime["title"])
        if language == "en"
        else anime["title"]
    )
    anime["display_genres"] = localize_genres(anime.get("genre"), language)
    anime["display_description"] = (
        (anime.get("synopsis_en") or anime.get("description"))
        if language == "en"
        else (anime.get("description") or anime.get("synopsis_en"))
    )

    if user_age < 18 and "Ecchi" in str(anime.get("genre", "")):
        flash("Accès restreint en raison de votre âge.", "danger")
        return redirect("/catalog")
    if "Hentai" in str(anime.get("genre", "")) and not has_adult_hentai_access(user[0]):
        flash("Le contenu Hentai est réservé aux comptes majeurs.", "danger")
        return redirect("/catalog")

    comments = db.execute(
        """
        SELECT anime_comments.*, users.username, users.role, users.avatar
        FROM anime_comments
        JOIN users ON users.id = anime_comments.user_id
        WHERE anime_comments.anime_id = ?
        ORDER BY anime_comments.created_at ASC, anime_comments.id ASC
        """,
        anime_id,
    )
    roots = [comment for comment in comments if not comment.get("parent_id")]
    replies = {}
    for comment in comments:
        if comment.get("parent_id"):
            replies.setdefault(comment["parent_id"], []).append(comment)

    reaction_counts = {}
    for comment in comments:
        reactions = db.execute(
            "SELECT reaction, COUNT(*) AS count FROM comment_reactions WHERE comment_id = ? GROUP BY reaction",
            comment["id"],
        )
        reaction_counts[comment["id"]] = {item["reaction"]: item["count"] for item in reactions}
    user_reactions = {
        row["comment_id"]: row["reaction"]
        for row in db.execute(
            "SELECT comment_id, reaction FROM comment_reactions WHERE user_id = ?",
            session["user_id"],
        )
    }

    return render_template(
        "detail.html",
        anime=anime,
        watchlist_ids=watchlist_ids,
        watched_ids=watched_ids,
        comments=roots,
        replies=replies,
        reaction_counts=reaction_counts,
        user_reactions=user_reactions,
    )


@app.route("/anime/<int:anime_id>/comment", methods=["POST"])
@login_required
def add_anime_comment(anime_id):
    """Add a comment or a reply to an anime page."""
    if not db.execute("SELECT id FROM anime WHERE id = ?", anime_id):
        flash("Anime introuvable.", "danger")
        return redirect("/catalog")

    content = request.form.get("content", "").strip()
    parent_id = request.form.get("parent_id", type=int)
    if not content:
        flash("Écrivez un commentaire avant de le publier.", "danger")
        return redirect(f"/anime/{anime_id}")
    if len(content) > 2000:
        flash("Comments cannot exceed 2000 characters.", "danger")
        return redirect(f"/anime/{anime_id}")

    if parent_id:
        parent = db.execute(
            "SELECT id, user_id FROM anime_comments WHERE id = ? AND anime_id = ?",
            parent_id,
            anime_id,
        )
        if not parent:
            flash("Le commentaire auquel vous répondez n’existe plus.", "danger")
            return redirect(f"/anime/{anime_id}")

    attachment = request.files.get("attachment")
    attachment_name = ""
    attachment_path = ""
    if attachment and attachment.filename:
        if "." not in attachment.filename:
            flash("Cette pièce jointe n’a pas d’extension.", "danger")
            return redirect(f"/anime/{anime_id}#comments")
        extension = attachment.filename.rsplit(".", 1)[1].lower()
        if extension not in {"png", "jpg", "jpeg", "gif", "webp", "pdf", "txt", "zip"}:
            flash("Format de pièce jointe non autorisé.", "danger")
            return redirect(f"/anime/{anime_id}#comments")
        attachment_name = secure_filename(attachment.filename)
        attachment_path = f"comments/{uuid.uuid4().hex}.{extension}"
        destination = os.path.join(app.config["UPLOAD_FOLDER"], attachment_path)
        os.makedirs(os.path.dirname(destination), exist_ok=True)
        attachment.save(destination)

    comment_id = db.execute(
        """
        INSERT INTO anime_comments
        (anime_id, user_id, parent_id, content, attachment_name, attachment_path)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        anime_id,
        session["user_id"],
        parent_id,
        content,
        attachment_name,
        attachment_path,
    )
    if parent_id and parent[0]["user_id"] != session["user_id"]:
        db.execute(
            """
            INSERT INTO notifications
            (user_id, actor_id, anime_id, comment_id, type, message)
            VALUES (?, ?, ?, ?, 'comment_reply', 'a répondu à votre commentaire.')
            """,
            parent[0]["user_id"],
            session["user_id"],
            anime_id,
            comment_id,
        )
    flash("Commentaire publié.", "success")
    return redirect(f"/anime/{anime_id}#comments")


@app.route("/anime/<int:anime_id>/delete", methods=["POST"])
@login_required
def delete_anime(anime_id):
    current_user = db.execute(
        "SELECT role FROM users WHERE id = ?",
        session["user_id"],
    )
    if not current_user or current_user[0].get("role") != "Senpai Modo":
        flash("Seuls les Senpai Modo peuvent supprimer un anime.", "danger")
        return redirect("/catalog")
    if not db.execute("SELECT id FROM anime WHERE id = ?", anime_id):
        flash("Anime introuvable.", "danger")
        return redirect("/catalog")

    with sqlite3.connect(DB_PATH) as connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(
            """
            DELETE FROM comment_reactions
            WHERE comment_id IN (SELECT id FROM anime_comments WHERE anime_id = ?)
            """,
            (anime_id,),
        )
        connection.execute("DELETE FROM anime_comments WHERE anime_id = ?", (anime_id,))
        connection.execute("DELETE FROM notifications WHERE anime_id = ?", (anime_id,))
        connection.execute("DELETE FROM anime WHERE id = ?", (anime_id,))
        connection.commit()

    flash("Anime supprimé du catalogue.", "success")
    return redirect("/catalog")


@app.route("/anime/comment/<int:comment_id>/react", methods=["POST"])
@login_required
def react_to_comment(comment_id):
    reaction = request.form.get("reaction", "")
    if reaction not in ("like", "love", "laugh"):
        flash("Réaction invalide.", "danger")
        return redirect(request.referrer or "/")
    comment = db.execute(
        "SELECT anime_id FROM anime_comments WHERE id = ?",
        comment_id,
    )
    if not comment:
        flash("Commentaire introuvable.", "danger")
        return redirect(request.referrer or "/")
    existing = db.execute(
        "SELECT id, reaction FROM comment_reactions WHERE comment_id = ? AND user_id = ?",
        comment_id,
        session["user_id"],
    )
    if existing and existing[0]["reaction"] == reaction:
        db.execute("DELETE FROM comment_reactions WHERE id = ?", existing[0]["id"])
    elif existing:
        db.execute(
            "UPDATE comment_reactions SET reaction = ? WHERE id = ?",
            reaction,
            existing[0]["id"],
        )
    else:
        db.execute(
            "INSERT INTO comment_reactions (comment_id, user_id, reaction) VALUES (?, ?, ?)",
            comment_id,
            session["user_id"],
            reaction,
        )
    return redirect(f"/anime/{comment[0]['anime_id']}#comment-{comment_id}")


@app.route("/notifications/read/<int:notification_id>", methods=["POST"])
@login_required
def read_notification(notification_id):
    notification = db.execute(
        "SELECT anime_id, type FROM notifications WHERE id = ? AND user_id = ?",
        notification_id,
        session["user_id"],
    )
    if notification:
        db.execute(
            "UPDATE notifications SET read_at = CURRENT_TIMESTAMP WHERE id = ? AND user_id = ?",
            notification_id,
            session["user_id"],
        )
        if notification[0]["anime_id"]:
            return redirect(f"/anime/{notification[0]['anime_id']}#comments")
        if notification[0]["type"] == "fanart_reply":
            return redirect("/fanarts")
        if notification[0]["type"] in ("friend_request", "friend_accept"):
            return redirect("/social")
    return redirect(request.referrer or "/")


@app.route("/notifications/read-all", methods=["POST"])
@login_required
def read_all_notifications():
    db.execute(
        "UPDATE notifications SET read_at = CURRENT_TIMESTAMP WHERE user_id = ? AND read_at IS NULL",
        session["user_id"],
    )
    return redirect(request.referrer or "/")


@app.route("/api/realtime")
@login_required
def realtime_state():
    user_id = session["user_id"]
    unread_count = db.execute(
        "SELECT COUNT(*) AS count FROM notifications WHERE user_id = ? AND read_at IS NULL",
        user_id,
    )[0]["count"]
    debates_version = db.execute(
        "SELECT COALESCE(MAX(id), 0) AS version FROM debates"
    )[0]["version"]
    debate_messages_version = db.execute(
        "SELECT COALESCE(MAX(id), 0) AS version FROM debate_messages"
    )[0]["version"]
    return jsonify({
        "notifications": unread_count,
        "debates": max(debates_version, debate_messages_version),
    })


@app.route("/change_username", methods=["POST"])
@login_required
def change_username():
    is_english = session.get("language") == "en"
    username = request.form.get("username", "").strip()
    if len(username) < 3 or len(username) > 30:
        flash("Username must be between 3 and 30 characters." if is_english else "Le nom d’utilisateur doit contenir entre 3 et 30 caractères.", "danger")
        return redirect("/account")
    if db.execute(
        "SELECT id FROM users WHERE lower(username) = ? AND id != ?",
        username.lower(),
        session["user_id"],
    ):
        flash("That username is already taken." if is_english else "Ce nom d’utilisateur est déjà utilisé.", "danger")
        return redirect("/account")
    db.execute(
        "UPDATE users SET username = ? WHERE id = ?",
        username,
        session["user_id"],
    )
    flash("Username updated." if is_english else "Nom d’utilisateur modifié.", "success")
    return redirect("/account")


@app.route("/account", methods=["GET"])
@login_required
def account():
    """Display user account settings, watchlist, and watched history"""
    user = db.execute("SELECT * FROM users WHERE id = ?", session["user_id"])
    if not user:
        return redirect("/logout")

    current_user = user[0]
    shared_wallpapers = db.execute(
        """SELECT shared_wallpapers.*, users.username AS uploader_name
           FROM shared_wallpapers LEFT JOIN users ON users.id = shared_wallpapers.uploader_id
           ORDER BY shared_wallpapers.created_at DESC, shared_wallpapers.id DESC"""
    )

    # Watchlist items
    watchlist_str = current_user.get("watchlist", "") or ""
    watchlist_ids = [item.strip() for item in watchlist_str.split(",") if item.strip()]
    watchlist_animes = []
    if watchlist_ids:
        placeholders = ", ".join(["?"] * len(watchlist_ids))
        watchlist_animes = db.execute(f"SELECT * FROM anime WHERE id IN ({placeholders})", *watchlist_ids)

    for wa in watchlist_animes:
        if "id" not in wa and "anime_id" in wa:
            wa["id"] = wa["anime_id"]
        wa["display_title"] = (wa.get("title_en") or wa.get("title")) if session.get("language") == "en" else wa.get("title")
        wa["display_genre"] = ", ".join(localize_genres(wa.get("genre"), session.get("language", "fr")))

    # Watched items
    watched_str = current_user.get("watched", "") or ""
    watched_ids = [item.strip() for item in watched_str.split(",") if item.strip()]
    watched_animes = []
    if watched_ids:
        placeholders = ", ".join(["?"] * len(watched_ids))
        watched_animes = db.execute(f"SELECT * FROM anime WHERE id IN ({placeholders})", *watched_ids)

    for w in watched_animes:
        if "id" not in w and "anime_id" in w:
            w["id"] = w["anime_id"]
        w["display_title"] = (w.get("title_en") or w.get("title")) if session.get("language") == "en" else w.get("title")
        w["display_genre"] = ", ".join(localize_genres(w.get("genre"), session.get("language", "fr")))

    pending_claims = []
    if current_user["role"] == "Kohai":
        pending_claims = db.execute(
            "SELECT * FROM anime_claims WHERE user_id = ? ORDER BY created_at DESC",
            session["user_id"],
        )
    elif current_user["role"] in ("Senpai", "Senpai Modo"):
        pending_claims = db.execute(
            """
            SELECT anime_claims.*, users.username
            FROM anime_claims JOIN users ON users.id = anime_claims.user_id
            WHERE anime_claims.status = 'pending'
            ORDER BY anime_claims.created_at DESC
            """,
        )
    return render_template(
        "account.html",
        user=current_user,
        animes=watchlist_animes,
        watched_animes=watched_animes,
        watchlist_ids=watchlist_ids,
        watched_ids=watched_ids,
        pending_claims=pending_claims,
        shared_wallpapers=shared_wallpapers,
    )


@app.route("/account/import_animesama", methods=["POST"])
@login_required
def import_animesama_list():
    """Merge an Anime-Sama library export into the user's tracking lists."""
    file = request.files.get("animesama_export")
    if not file or not file.filename:
        flash("Choisissez le fichier JSON exporté depuis Anime-Sama." if session.get("language") != "en" else "Choose the JSON file exported from Anime-Sama.", "danger")
        return redirect("/account")

    if not file.filename.lower().endswith(".json"):
        flash("Le fichier doit être au format JSON." if session.get("language") != "en" else "The file must be in JSON format.", "danger")
        return redirect("/account")

    raw = file.stream.read(10 * 1024 * 1024 + 1)
    if len(raw) > 10 * 1024 * 1024:
        flash("Le fichier dépasse la limite de 10 Mo." if session.get("language") != "en" else "The file exceeds the 10 MB limit.", "danger")
        return redirect("/account")
    try:
        payload = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        flash("Le fichier JSON est illisible." if session.get("language") != "en" else "The JSON file could not be read.", "danger")
        return redirect("/account")

    if not isinstance(payload, dict) or payload.get("_app") != "anime-sama" or not isinstance(payload.get("data"), dict):
        flash("Ce fichier n’est pas un export de bibliothèque Anime-Sama valide." if session.get("language") != "en" else "This is not a valid Anime-Sama library export.", "danger")
        return redirect("/account")

    export_data = payload["data"]

    def export_array(key):
        value = export_data.get(key, "[]")
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except json.JSONDecodeError:
                return []
        return value if isinstance(value, list) else []

    def normalized_title(value):
        return anime_search_words(str(value or ""))

    def animesama_slug(value):
        try:
            parsed = urlparse(str(value or ""))
            if not parsed.hostname or not parsed.hostname.endswith("anime-sama.tv"):
                return ""
            parts = [unquote(part) for part in parsed.path.split("/") if part]
            if "catalogue" not in parts:
                return ""
            index = parts.index("catalogue")
            return parts[index + 1].lower() if index + 1 < len(parts) else ""
        except (ValueError, IndexError):
            return ""

    anime_rows = db.execute(
        "SELECT id, title, COALESCE(title_en, '') AS title_en, "
        "COALESCE(alternate_titles, '') AS alternate_titles, COALESCE(website_1, '') AS website_1 "
        "FROM anime"
    )
    by_title = {}
    by_slug = {}
    for anime in anime_rows:
        anime_id = str(anime["id"])
        titles = [anime["title"], anime["title_en"]]
        titles.extend((anime["alternate_titles"] or "").split("|"))
        for name in titles:
            key = normalized_title(name)
            if key:
                by_title.setdefault(key, set()).add(anime_id)
        slug = animesama_slug(anime["website_1"])
        if slug:
            by_slug.setdefault(slug, set()).add(anime_id)

    def resolve_item(name, url):
        slug = animesama_slug(url)
        matches = by_slug.get(slug, set()) if slug else set()
        if not matches:
            matches = by_title.get(normalized_title(name), set())
        return min(matches, key=lambda value: int(value)) if matches else None

    imported_watch = set()
    imported_watched = set()
    unmatched = []

    def collect(url_key, name_key, destination):
        urls = export_array(url_key)
        names = export_array(name_key)
        for index in range(max(len(urls), len(names))):
            url = urls[index] if index < len(urls) else ""
            name = names[index] if index < len(names) else ""
            anime_id = resolve_item(name, url)
            if anime_id:
                destination.add(anime_id)
            elif name or url:
                unmatched.append(str(name or url))

    collect("watchlistUrl", "watchlistNom", imported_watch)
    collect("favoriUrl", "favoriNom", imported_watch)
    collect("histoUrl", "histoNom", imported_watch)
    collect("vuUrl", "vuNom", imported_watched)

    if not (imported_watch or imported_watched):
        flash("Aucun anime de l’export n’a été reconnu dans le catalogue." if session.get("language") != "en" else "No anime in this export matched the catalog.", "warning")
        return redirect("/account")

    connection = sqlite3.connect(DB_PATH)
    user_columns = {row[1] for row in connection.execute("PRAGMA table_info(users)")}
    if "watchlist" not in user_columns:
        connection.execute("ALTER TABLE users ADD COLUMN watchlist TEXT DEFAULT ''")
    if "watched" not in user_columns:
        connection.execute("ALTER TABLE users ADD COLUMN watched TEXT DEFAULT ''")
    connection.commit()
    connection.close()
    current = db.execute("SELECT watchlist, watched FROM users WHERE id = ?", session["user_id"])[0]

    current_watch = {value.strip() for value in (current.get("watchlist") or "").split(",") if value.strip()}
    current_watched = {value.strip() for value in (current.get("watched") or "").split(",") if value.strip()}
    added_watch = imported_watch - current_watch - current_watched
    added_watched = imported_watched - current_watched
    current_watch.update(imported_watch)
    current_watched.update(imported_watched)
    current_watch.difference_update(current_watched)

    db.execute(
        "UPDATE users SET watchlist = ?, watched = ? WHERE id = ?",
        ", ".join(sorted(current_watch, key=int)),
        ", ".join(sorted(current_watched, key=int)),
        session["user_id"],
    )

    if session.get("language") == "en":
        message = f"Import complete: {len(added_watch)} added to To watch and {len(added_watched)} marked watched. {len(unmatched)} not found."
    else:
        message = f"Import terminé : {len(added_watch)} ajouté(s) à « À voir » et {len(added_watched)} marqué(s) comme vu(s). {len(unmatched)} non reconnu(s)."
    flash(message, "success")
    return redirect("/account")


@app.route("/profile/<int:user_id>")
@login_required
def user_profile(user_id):
    current_user = db.execute("SELECT id, role FROM users WHERE id = ?", session["user_id"])
    profile = db.execute(
        "SELECT id, username, age, avatar, role FROM users WHERE id = ?",
        user_id,
    )
    if not current_user or not profile:
        flash("Profil introuvable.", "danger")
        return redirect("/social")
    return render_template(
        "profile.html",
        profile=profile[0],
        can_manage_roles=current_user[0]["role"] == "Senpai Modo",
    )


@app.route("/profile/<int:user_id>/report", methods=["POST"])
@login_required
def report_user(user_id):
    if user_id == session["user_id"]:
        flash("Vous ne pouvez pas vous signaler vous-même.", "danger")
        return redirect("/profile/%s" % user_id)
    if not db.execute("SELECT id FROM users WHERE id = ?", user_id):
        flash("Utilisateur introuvable.", "danger")
        return redirect("/social")

    reason = request.form.get("reason", "").strip()
    if len(reason) > 500:
        flash("La raison du signalement est trop longue.", "danger")
        return redirect("/profile/%s" % user_id)
    if db.execute(
        "SELECT id FROM user_reports WHERE reported_user_id = ? AND reporter_id = ?",
        user_id,
        session["user_id"],
    ):
        flash("Vous avez déjà signalé cet utilisateur.", "info")
        return redirect("/profile/%s" % user_id)

    db.execute(
        "INSERT INTO user_reports (reported_user_id, reporter_id, reason) VALUES (?, ?, ?)",
        user_id,
        session["user_id"],
        reason,
    )
    flash("Utilisateur signalé. Merci pour votre aide.", "success")
    return redirect("/profile/%s" % user_id)


@app.route("/profile/<int:user_id>/role", methods=["POST"])
@login_required
def change_user_role(user_id):
    current_user = db.execute("SELECT role FROM users WHERE id = ?", session["user_id"])
    role = request.form.get("role")
    if not current_user or current_user[0]["role"] != "Senpai Modo":
        flash("Seuls les Senpai Modo peuvent changer les rôles.", "danger")
        return redirect("/social")
    if role not in ("Kohai", "Senpai", "Senpai Modo"):
        flash("Rôle invalide.", "danger")
        return redirect(f"/profile/{user_id}")
    db.execute("UPDATE users SET role = ? WHERE id = ?", role, user_id)
    flash("Rôle mis à jour.", "success")
    return redirect(f"/profile/{user_id}")


@app.route("/moderation")
@login_required
def moderation():
    current_user = db.execute(
        "SELECT role FROM users WHERE id = ?",
        session["user_id"],
    )
    if not current_user or current_user[0]["role"] != "Senpai Modo":
        flash("Cette page est réservée aux Senpai Modo.", "danger")
        return redirect("/")

    users = db.execute(
        """
        SELECT id, username, age, birthdate, created_at, role, COALESCE(banned, 0) AS banned
        , COALESCE(ban_reason, '') AS ban_reason
        FROM users
        WHERE id != ?
        ORDER BY username COLLATE NOCASE ASC
        """,
        session["user_id"],
    )
    debate_reports = db.execute(
        """
        SELECT debate_reports.id, debate_reports.reason, debate_reports.created_at,
               debates.id AS debate_id, debates.title AS debate_title,
               reporter.username AS reporter_name
        FROM debate_reports
        JOIN debates ON debates.id = debate_reports.debate_id
        JOIN users reporter ON reporter.id = debate_reports.reporter_id
        WHERE COALESCE(debate_reports.resolved, 0) = 0
        ORDER BY debate_reports.created_at DESC, debate_reports.id DESC
        """
    )
    user_reports = db.execute(
        """
        SELECT user_reports.id, user_reports.reason, user_reports.created_at,
               reported_user.id AS reported_user_id, reported_user.username AS reported_username,
               reporter.username AS reporter_name
        FROM user_reports
        JOIN users reported_user ON reported_user.id = user_reports.reported_user_id
        JOIN users reporter ON reporter.id = user_reports.reporter_id
        WHERE COALESCE(user_reports.resolved, 0) = 0
        ORDER BY user_reports.created_at DESC, user_reports.id DESC
        """
    )
    return render_template(
        "moderation.html",
        users=users,
        debate_reports=debate_reports,
        user_reports=user_reports,
    )


@app.route("/moderation/user/<int:user_id>/role", methods=["POST"])
@login_required
def moderate_user_role(user_id):
    current_user = db.execute("SELECT role FROM users WHERE id = ?", session["user_id"])
    if not current_user or current_user[0]["role"] != "Senpai Modo":
        flash("Seuls les Senpai Modo peuvent gérer les utilisateurs.", "danger")
        return redirect("/")
    if user_id == session["user_id"]:
        flash("Vous ne pouvez pas modifier votre propre rôle ici.", "danger")
        return redirect("/moderation")

    role = request.form.get("role")
    if role not in ("Kohai", "Senpai", "Senpai Modo"):
        flash("Rôle invalide.", "danger")
        return redirect("/moderation")
    db.execute("UPDATE users SET role = ? WHERE id = ?", role, user_id)
    flash("Rôle mis à jour.", "success")
    return redirect("/moderation")


@app.route("/moderation/user/<int:user_id>/ban", methods=["POST"])
@login_required
def moderate_user_ban(user_id):
    current_user = db.execute("SELECT role FROM users WHERE id = ?", session["user_id"])
    if not current_user or current_user[0]["role"] != "Senpai Modo":
        flash("Seuls les Senpai Modo peuvent bannir des utilisateurs.", "danger")
        return redirect("/")
    if user_id == session["user_id"]:
        flash("Vous ne pouvez pas vous bannir vous-même.", "danger")
        return redirect("/moderation")

    user = db.execute("SELECT COALESCE(banned, 0) AS banned FROM users WHERE id = ?", user_id)
    if not user:
        flash("Utilisateur introuvable.", "danger")
        return redirect("/moderation")
    new_status = 0 if user[0]["banned"] else 1
    reason = request.form.get("ban_reason", "").strip() if new_status else ""
    if new_status and not reason:
        reason = "Votre compte enfreint les règles de la communauté."
    db.execute(
        "UPDATE users SET banned = ?, ban_reason = ? WHERE id = ?",
        new_status, reason if new_status else "", user_id,
    )
    flash("Utilisateur débanni." if not new_status else "Utilisateur banni.", "success")
    return redirect("/moderation")


def _anime_id():
    row = db.execute("SELECT COALESCE(MAX(id), 0) + 1 AS next_id FROM anime")
    return row[0]["next_id"]


@app.route("/anime/add", methods=["POST"])
@login_required
def add_anime():
    current_user = db.execute("SELECT role FROM users WHERE id = ?", session["user_id"])
    if not current_user or current_user[0]["role"] not in ("Senpai", "Senpai Modo"):
        flash("Seuls les Senpai peuvent ajouter un anime.", "danger")
        return redirect("/catalog")

    title = request.form.get("title", "").strip()
    alternate_titles_input = request.form.get("alternate_titles", "").strip()
    genre = submitted_genres()
    description = request.form.get("description", "").strip()
    image_url = request.form.get("image_url", "").strip()
    image_file = request.files.get("image_file")
    if image_file and image_file.filename:
        extension = image_file.filename.rsplit(".", 1)[-1].lower() if "." in image_file.filename else ""
        if extension not in {"png", "jpg", "jpeg", "gif", "webp"}:
            flash("L’affiche doit être une image PNG, JPG, GIF ou WebP.", "danger")
            return redirect("/catalog")
        image_name = f"anime_{uuid.uuid4().hex}.{extension}"
        image_file.save(os.path.join(app.config["UPLOAD_FOLDER"], image_name))
        image_url = f"/static/uploads/{image_name}"
    try:
        episodes = int(request.form.get("episodes", 0))
        release_year = int(request.form.get("release_year", 0))
        rating = float(request.form.get("rating", 0))
    except (TypeError, ValueError):
        flash("Les informations numériques de l’anime sont invalides.", "danger")
        return redirect("/catalog")
    if not title or episodes < 0 or release_year < 0 or rating < 0 or rating > 10:
        flash("Titre ou informations de l’anime invalides.", "danger")
        return redirect("/catalog")
    if db.execute("SELECT id FROM anime WHERE lower(title) = ? LIMIT 1", title.lower()):
        flash("Cet anime existe déjà.", "info")
        return redirect("/catalog")

    anime_id = _anime_id()
    alternate_titles = []
    for alternate_title in alternate_titles_input.split(","):
        alternate_title = alternate_title.strip()
        if alternate_title and alternate_title.lower() != title.lower() and alternate_title.lower() not in {name.lower() for name in alternate_titles}:
            alternate_titles.append(alternate_title)
    db.execute(
        """
        INSERT INTO anime
        (id, title, alternate_titles, genre, episodes, release_year, rating, website_1, website_2, website_3, image_url, description)
        VALUES (?, ?, ?, ?, ?, ?, ?, '', '', '', ?, ?)
        """,
        anime_id, title, " | ".join(alternate_titles), genre, episodes, release_year, rating, image_url, description,
    )
    flash("Anime ajouté au catalogue.", "success")
    return redirect(f"/anime/{anime_id}")


@app.route("/anime/<int:anime_id>/edit", methods=["POST"])
@login_required
def edit_anime(anime_id):
    current_user = db.execute(
        "SELECT role FROM users WHERE id = ?",
        session["user_id"],
    )
    if not current_user or current_user[0]["role"] not in ("Senpai", "Senpai Modo"):
        flash("Seuls les Senpai peuvent modifier un anime.", "danger")
        return redirect(f"/anime/{anime_id}")

    anime = db.execute("SELECT * FROM anime WHERE id = ?", anime_id)
    if not anime:
        flash("Anime introuvable.", "danger")
        return redirect("/catalog")

    title = request.form.get("title", "").strip()
    genre = submitted_genres()
    description = request.form.get("description", "").strip()
    alternate_titles_input = request.form.get("alternate_titles", "").strip()
    image_url = request.form.get("image_url", "").strip()
    website_1 = request.form.get("website_1", "").strip()
    website_2 = request.form.get("website_2", "").strip()
    website_3 = request.form.get("website_3", "").strip()
    try:
        episodes = int(request.form.get("episodes", 0))
        release_year = int(request.form.get("release_year", 0))
        rating = float(request.form.get("rating", 0))
    except (TypeError, ValueError):
        flash("Les informations numériques de l’anime sont invalides.", "danger")
        return redirect(f"/anime/{anime_id}")

    if (
        not title
        or episodes < 0
        or release_year < 0
        or rating < 0
        or rating > 10
    ):
        flash("Titre ou informations de l’anime invalides.", "danger")
        return redirect(f"/anime/{anime_id}")
    if db.execute(
        "SELECT id FROM anime WHERE lower(title) = ? AND id != ? LIMIT 1",
        title.lower(),
        anime_id,
    ):
        flash("Un autre anime porte déjà ce titre.", "danger")
        return redirect(f"/anime/{anime_id}")

    image_file = request.files.get("image_file")
    if image_file and image_file.filename:
        extension = (
            image_file.filename.rsplit(".", 1)[-1].lower()
            if "." in image_file.filename
            else ""
        )
        if extension not in {"png", "jpg", "jpeg", "gif", "webp"}:
            flash("L’affiche doit être une image PNG, JPG, GIF ou WebP.", "danger")
            return redirect(f"/anime/{anime_id}")
        image_name = f"anime_{uuid.uuid4().hex}.{extension}"
        image_file.save(os.path.join(app.config["UPLOAD_FOLDER"], image_name))
        image_url = f"/static/uploads/{image_name}"
    if not image_url:
        image_url = anime[0].get("image_url") or ""

    alternate_titles = []
    for alternate_title in alternate_titles_input.replace("|", ",").split(","):
        alternate_title = alternate_title.strip()
        if (
            alternate_title
            and alternate_title.lower() != title.lower()
            and alternate_title.lower() not in {
                name.lower() for name in alternate_titles
            }
        ):
            alternate_titles.append(alternate_title)

    db.execute(
        """
        UPDATE anime
        SET title = ?, alternate_titles = ?, genre = ?, episodes = ?,
            release_year = ?, rating = ?, image_url = ?, description = ?,
            website_1 = ?, website_2 = ?, website_3 = ?
        WHERE id = ?
        """,
        title,
        " | ".join(alternate_titles),
        genre,
        episodes,
        release_year,
        rating,
        image_url,
        description,
        website_1,
        website_2,
        website_3,
        anime_id,
    )
    flash("Informations de l’anime mises à jour.", "success")
    return redirect(f"/anime/{anime_id}")


@app.route("/anime/claim", methods=["POST"])
@login_required
def claim_anime():
    title = request.form.get("title", "").strip()
    genre = submitted_genres()
    description = request.form.get("description", "").strip()
    image_url = request.form.get("image_url", "").strip()
    image_file = request.files.get("image_file")
    if not title:
        flash("Indiquez le titre de l’anime.", "danger")
        return redirect("/catalog")
    try:
        episodes = int(request.form.get("episodes", 0))
        release_year = int(request.form.get("release_year", 0))
        rating = float(request.form.get("rating", 0))
    except (TypeError, ValueError):
        flash("Les informations numériques de l’anime sont invalides.", "danger")
        return redirect("/catalog")
    if episodes < 0 or release_year < 0 or rating < 0 or rating > 10:
        flash("Les informations numériques de l’anime sont invalides.", "danger")
        return redirect("/catalog")
    if image_file and image_file.filename:
        extension = image_file.filename.rsplit(".", 1)[-1].lower() if "." in image_file.filename else ""
        if extension not in {"png", "jpg", "jpeg", "gif", "webp"}:
            flash("L’affiche doit être une image PNG, JPG, GIF ou WebP.", "danger")
            return redirect("/catalog")
        image_name = f"anime_request_{uuid.uuid4().hex}.{extension}"
        image_file.save(os.path.join(app.config["UPLOAD_FOLDER"], image_name))
        image_url = f"/static/uploads/{image_name}"
    existing = db.execute(
        "SELECT id FROM anime_claims WHERE user_id = ? AND lower(title) = ? AND status = 'pending'",
        session["user_id"], title.lower(),
    )
    if existing:
        flash("Vous avez déjà revendiqué cet anime.", "info")
    else:
        db.execute(
            """
            INSERT INTO anime_claims
            (user_id, title, genre, description, episodes, release_year, rating, image_url)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            session["user_id"], title, genre, description, episodes, release_year, rating, image_url,
        )
        flash("Demande d’anime envoyée aux Senpai.", "success")
    return redirect("/catalog")


@app.route("/anime/claims/<int:claim_id>/<action>", methods=["POST"])
@login_required
def review_anime_claim(claim_id, action):
    current_user = db.execute("SELECT role FROM users WHERE id = ?", session["user_id"])
    if not current_user or current_user[0]["role"] not in ("Senpai", "Senpai Modo"):
        flash("Seuls les Senpai peuvent valider une revendication.", "danger")
        return redirect("/account")
    claim = db.execute("SELECT * FROM anime_claims WHERE id = ? AND status = 'pending'", claim_id)
    if not claim:
        flash("Revendication introuvable.", "danger")
        return redirect("/account")
    if action == "reject":
        db.execute("UPDATE anime_claims SET status = 'rejected' WHERE id = ?", claim_id)
        flash("Revendication refusée.", "info")
    elif action == "approve":
        anime_id = _anime_id()
        db.execute(
            """
            INSERT INTO anime
            (id, title, genre, episodes, release_year, rating, website_1, website_2, website_3, image_url, description)
            VALUES (?, ?, ?, ?, ?, ?, '', '', 'https://aniverse.fr/', ?, ?)
            """,
            anime_id, claim[0]["title"], claim[0]["genre"],
            claim[0].get("episodes", 0) or 0,
            claim[0].get("release_year", 0) or 0,
            claim[0].get("rating", 0) or 0,
            claim[0].get("image_url", "") or "",
            claim[0]["description"],
        )
        db.execute("UPDATE anime_claims SET status = 'approved' WHERE id = ?", claim_id)
        flash("Revendication validée et anime ajouté.", "success")
        return redirect(f"/anime/{anime_id}")
    else:
        flash("Action invalide.", "danger")
    return redirect("/account")


@app.route("/set_avatar", methods=["POST"])
@login_required
def set_avatar():
    is_english = session.get("language") == "en"
    file = request.files.get("avatar")
    if not file or not file.filename:
        flash("Choose a profile picture." if is_english else "Choisissez une photo de profil.", "danger")
        return redirect("/account")

    ext = file.filename.rsplit(".", 1)[1].lower() if "." in file.filename else ""
    if ext not in {"png", "jpg", "jpeg", "gif", "webp"}:
        flash("The image must be PNG, JPG, GIF, or WEBP." if is_english else "La photo doit être au format PNG, JPG, GIF ou WEBP.", "danger")
        return redirect("/account")

    filename = f"avatar_{session['user_id']}_{uuid.uuid4().hex}.{ext}"
    avatars_folder = os.path.join(app.config["UPLOAD_FOLDER"], "avatars")
    os.makedirs(avatars_folder, exist_ok=True)
    file.save(os.path.join(avatars_folder, filename))
    db.execute("UPDATE users SET avatar = ? WHERE id = ?", filename, session["user_id"])
    flash("Profile picture updated." if is_english else "Photo de profil mise à jour.", "success")
    return redirect("/account")


@app.route("/avatar/<filename>")
@login_required
def user_avatar(filename):
    if os.path.basename(filename) != filename:
        return redirect("/static/icon_luffy.svg")
    return send_from_directory(os.path.join(app.config["UPLOAD_FOLDER"], "avatars"), filename)


@app.route("/social", methods=["GET"])
@login_required
def social():
    current_id = session["user_id"]
    user_query = request.args.get("q", "").strip()
    users = db.execute(
        "SELECT id, username, avatar, role, COALESCE(banned, 0) AS banned FROM users "
        "WHERE id != ? AND COALESCE(banned, 0) = 0 AND (? = '' OR username LIKE ? COLLATE NOCASE) ORDER BY username ASC",
        current_id,
        user_query,
        f"%{user_query}%",
    )
    friendships = db.execute(
        "SELECT id, requester_id, receiver_id, status FROM friendships WHERE requester_id = ? OR receiver_id = ?",
        current_id,
        current_id,
    )
    relation = {}
    friends = []
    incoming_requests = []
    outgoing_requests = []
    for friendship in friendships:
        other_id = friendship["receiver_id"] if friendship["requester_id"] == current_id else friendship["requester_id"]
        relation[other_id] = friendship
        if friendship["status"] == "accepted":
            friends.append(other_id)
        elif friendship["status"] == "pending" and friendship["receiver_id"] == current_id:
            incoming_requests.append(friendship)
        elif friendship["status"] == "pending" and friendship["requester_id"] == current_id:
            outgoing_requests.append(friendship)

    messages = db.execute(
        """
        SELECT m.*, sender.username AS sender_name, sender.avatar AS sender_avatar,
               receiver.username AS receiver_name, receiver.avatar AS receiver_avatar
        FROM messages m
        JOIN users sender ON sender.id = m.sender_id
        JOIN users receiver ON receiver.id = m.receiver_id
        WHERE m.sender_id = ? OR m.receiver_id = ?
        ORDER BY m.created_at ASC, m.id ASC
        """,
        current_id,
        current_id,
    )
    db.execute(
        "UPDATE messages SET read_at = CURRENT_TIMESTAMP WHERE receiver_id = ? AND read_at IS NULL",
        current_id,
    )
    conversations = {}
    for message in messages:
        other_id = message["receiver_id"] if message["sender_id"] == current_id else message["sender_id"]
        if other_id in friends:
            conversations.setdefault(other_id, []).append(message)

    user_by_id = {user["id"]: user for user in users}
    friend_users = [user_by_id[user_id] for user_id in friends if user_id in user_by_id]
    incoming_users = [
        {
            **user_by_id[item["requester_id"]],
            "friendship_id": item["id"],
        }
        for item in incoming_requests
        if item["requester_id"] in user_by_id
    ]
    outgoing_users = [
        {
            **user_by_id[item["receiver_id"]],
            "friendship_id": item["id"],
        }
        for item in outgoing_requests
        if item["receiver_id"] in user_by_id
    ]
    return render_template(
        "social.html",
        users=users,
        friends=friend_users,
        incoming=incoming_users,
        outgoing=outgoing_users,
        relation=relation,
        conversations=conversations,
        discord_server_id=DISCORD_SERVER_ID,
        youtube_widgets=YOUTUBE_WIDGETS,
        user_query=user_query,
    )


@app.route("/friends/request/<int:user_id>", methods=["POST"])
@login_required
def request_friend(user_id):
    current_id = session["user_id"]
    if user_id == current_id or not db.execute("SELECT id FROM users WHERE id = ?", user_id):
        flash("Utilisateur invalide.", "danger")
        return redirect("/social")
    existing = db.execute(
        """
        SELECT id FROM friendships
        WHERE (requester_id = ? AND receiver_id = ?) OR (requester_id = ? AND receiver_id = ?)
        """,
        current_id, user_id, user_id, current_id,
    )
    if existing:
        flash("Une demande existe déjà ou vous êtes déjà amis.", "info")
    else:
        db.execute(
            "INSERT INTO friendships (requester_id, receiver_id, status) VALUES (?, ?, 'pending')",
            current_id, user_id,
        )
        db.execute(
            """
            INSERT INTO notifications
            (user_id, actor_id, type, message)
            VALUES (?, ?, 'friend_request', 'vous a envoyé une demande d’amis.')
            """,
            user_id, current_id,
        )
        flash("Demande d’amis envoyée.", "success")
    return redirect("/social")


@app.route("/friends/cancel/<int:user_id>", methods=["POST"])
@login_required
def cancel_friend_request(user_id):
    db.execute(
        """
        DELETE FROM friendships
        WHERE requester_id = ? AND receiver_id = ? AND status = 'pending'
        """,
        session["user_id"], user_id,
    )
    flash("Demande d’amis annulée.", "info")
    return redirect("/social")


@app.route("/friends/respond/<int:requester_id>", methods=["POST"])
@login_required
def respond_friend(requester_id):
    action = request.form.get("action")
    friendship = db.execute(
        "SELECT id FROM friendships WHERE requester_id = ? AND receiver_id = ? AND status = 'pending'",
        requester_id, session["user_id"],
    )
    if not friendship:
        flash("Demande introuvable.", "danger")
    elif action == "accept":
        db.execute("UPDATE friendships SET status = 'accepted' WHERE id = ?", friendship[0]["id"])
        db.execute(
            """
            INSERT INTO notifications
            (user_id, actor_id, type, message)
            VALUES (?, ?, 'friend_accept', 'a accepté votre demande d’amis.')
            """,
            requester_id, session["user_id"],
        )
        flash("Demande acceptée.", "success")
    else:
        db.execute("DELETE FROM friendships WHERE id = ?", friendship[0]["id"])
        flash("Demande refusée.", "info")
    return redirect("/social")


@app.route("/messages/<int:user_id>", methods=["POST"])
@login_required
def send_message(user_id):
    content = request.form.get("content", "").strip()
    current_id = session["user_id"]
    friends = db.execute(
        """
        SELECT id FROM friendships
        WHERE status = 'accepted'
          AND ((requester_id = ? AND receiver_id = ?) OR (requester_id = ? AND receiver_id = ?))
        """,
        current_id, user_id, user_id, current_id,
    )
    if not friends:
        flash("Vous devez être amis pour envoyer un message.", "danger")
        return redirect("/social")
    if not content or len(content) > 2000:
        flash("Écrivez un message de 1 à 2000 caractères.", "danger")
        return redirect("/social")
    db.execute(
        "INSERT INTO messages (sender_id, receiver_id, content) VALUES (?, ?, ?)",
        current_id, user_id, content,
    )
    return redirect(f"/social?chat={user_id}")


@app.route("/debates", methods=["GET", "POST"])
@login_required
def debates():
        if request.method == "POST":
            title = request.form.get("title", "").strip()
            description = request.form.get("description", "").strip()
            language = session.get("language", "fr")
            if language not in ("fr", "en"):
                language = "fr"
            if len(title) < 3 or len(title) > 150:
                flash("Le titre doit contenir entre 3 et 150 caractères.", "danger")
                return redirect("/debates")
            if len(description) > 1000:
                flash("La description est trop longue.", "danger")
                return redirect("/debates")
            db.execute(
                "INSERT INTO debates (creator_id, title, description, language) VALUES (?, ?, ?, ?)",
                session["user_id"], title, description, language,
            )
            flash("Débat publié.", "success")
            return redirect("/debates")

        debates_list = db.execute(
            """
            SELECT debates.*, users.username AS creator_name, users.avatar AS creator_avatar
            FROM debates JOIN users ON users.id = debates.creator_id
            ORDER BY debates.created_at DESC, debates.id DESC
            """
        )
        for debate in debates_list:
            debate["messages"] = db.execute(
                """
                SELECT debate_messages.id, debate_messages.debate_id,
                       debate_messages.user_id, debate_messages.content,
                       debate_messages.created_at, users.username, users.avatar,
                       COALESCE(debate_messages.language, ?) AS language
                FROM debate_messages JOIN users ON users.id = debate_messages.user_id
                WHERE debate_id = ? ORDER BY debate_messages.created_at ASC, debate_messages.id ASC
                """,
                debate["language"], debate["id"],
            )
        return render_template("debates.html", debates=debates_list)


@app.route("/debates/translate", methods=["POST"])
@login_required
def translate_debate_content():
    """Translate public debate text into the signed-in user's selected language."""
    payload = request.get_json(silent=True) or {}
    items = payload.get("items", [])
    target_language = session.get("language", "fr")
    if target_language not in ("fr", "en") or not isinstance(items, list) or len(items) > 100:
        return jsonify({"translations": {}}), 400

    pending = {}
    translations = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        key = str(item.get("id", ""))
        source_text = str(item.get("text", ""))[:2000]
        source_language = item.get("language")
        if source_language not in ("fr", "en") or not key or not source_text:
            continue
        if source_language == target_language:
            translations[key] = source_text
            continue
        cached = db.execute(
            """SELECT translated_text FROM debate_translations
               WHERE source_language = ? AND target_language = ? AND source_text = ?""",
            source_language, target_language, source_text,
        )
        if cached:
            translations[key] = cached[0]["translated_text"]
        else:
            pending[(key, source_language, source_text)] = None

    def translate_one(entry):
        key, source_language, source_text = entry
        try:
            response = requests.get(
                "https://translate.googleapis.com/translate_a/single",
                params={"client": "gtx", "sl": source_language, "tl": target_language,
                        "dt": "t", "q": source_text},
                timeout=12,
            )
            response.raise_for_status()
            data = response.json()
            translated = "".join(part[0] for part in data[0] if part and part[0])
            return key, source_language, source_text, translated or source_text
        except (requests.RequestException, ValueError, TypeError, IndexError):
            return key, source_language, source_text, source_text

    with ThreadPoolExecutor(max_workers=5) as executor:
        for key, source_language, source_text, translated in executor.map(translate_one, pending):
            translations[key] = translated
            if translated != source_text:
                db.execute(
                    """INSERT OR REPLACE INTO debate_translations
                       (source_language, target_language, source_text, translated_text)
                       VALUES (?, ?, ?, ?)""",
                    source_language, target_language, source_text, translated,
                )
    return jsonify({"translations": translations})


@app.route("/debates/<int:debate_id>/message", methods=["POST"])
@login_required
def add_debate_message(debate_id):
    content = request.form.get("content", "").strip()
    debate = db.execute(
        "SELECT id, language FROM debates WHERE id = ?",
        debate_id,
    )
    if not debate:
        flash("Débat introuvable.", "danger")
        return redirect("/debates")
    if not content or len(content) > 2000:
        flash("Le message doit contenir entre 1 et 2000 caractères.", "danger")
        return redirect("/debates")
    db.execute(
        "INSERT INTO debate_messages (debate_id, user_id, content, language) VALUES (?, ?, ?, ?)",
        debate_id, session["user_id"], content,
        session.get("language", "fr") if session.get("language") in ("fr", "en") else "fr",
    )
    return redirect("/debates")


@app.route("/debates/<int:debate_id>/report", methods=["POST"])
@login_required
def report_debate(debate_id):
    debate = db.execute(
        "SELECT id, language FROM debates WHERE id = ?",
        debate_id,
    )
    if not debate:
        flash("Débat introuvable.", "danger")
        return redirect("/debates")
    reason = request.form.get("reason", "").strip()
    if len(reason) > 500:
        flash("La raison du signalement est trop longue.", "danger")
        return redirect("/debates")
    if db.execute(
        "SELECT id FROM debate_reports WHERE debate_id = ? AND reporter_id = ?",
        debate_id,
        session["user_id"],
    ):
        flash("Vous avez déjà signalé ce débat.", "info")
        return redirect("/debates")

    db.execute(
        "INSERT INTO debate_reports (debate_id, reporter_id, reason) VALUES (?, ?, ?)",
        debate_id,
        session["user_id"],
        reason,
    )
    flash("Discussion signalée. Merci pour votre aide.", "success")
    return redirect("/debates")


@app.route("/debates/<int:debate_id>/delete", methods=["POST"])
@login_required
def delete_debate(debate_id):
    debate = db.execute(
        "SELECT creator_id FROM debates WHERE id = ?",
        debate_id,
    )
    if not debate:
        flash("Débat introuvable.", "danger")
        return redirect("/debates")

    current_user = db.execute(
        "SELECT role FROM users WHERE id = ?",
        session["user_id"],
    )
    is_moderator = current_user and current_user[0]["role"] == "Senpai Modo"
    if debate[0]["creator_id"] != session["user_id"] and not is_moderator:
        flash("Vous ne pouvez supprimer que vos propres débats.", "danger")
        return redirect("/debates")

    db.execute("DELETE FROM debate_messages WHERE debate_id = ?", debate_id)
    db.execute("DELETE FROM debate_reports WHERE debate_id = ?", debate_id)
    db.execute("DELETE FROM debates WHERE id = ?", debate_id)
    flash("Débat supprimé.", "success")
    return redirect("/debates" if not is_moderator else request.referrer or "/moderation")


@app.route("/moderation/debate-report/<int:report_id>/resolve", methods=["POST"])
@login_required
def resolve_debate_report(report_id):
    current_user = db.execute(
        "SELECT role FROM users WHERE id = ?",
        session["user_id"],
    )
    if not current_user or current_user[0]["role"] != "Senpai Modo":
        flash("Cette action est réservée aux Senpai Modo.", "danger")
        return redirect("/")

    report = db.execute(
        "SELECT id FROM debate_reports WHERE id = ?",
        report_id,
    )
    if not report:
        flash("Signalement introuvable.", "danger")
        return redirect("/moderation")

    db.execute(
        "UPDATE debate_reports SET resolved = 1 WHERE id = ?",
        report_id,
    )
    flash("Signalement supprimé.", "success")
    return redirect("/moderation")


@app.route("/moderation/user-report/<int:report_id>/resolve", methods=["POST"])
@login_required
def resolve_user_report(report_id):
    current_user = db.execute(
        "SELECT role FROM users WHERE id = ?",
        session["user_id"],
    )
    if not current_user or current_user[0]["role"] != "Senpai Modo":
        flash("Cette action est réservée aux Senpai Modo.", "danger")
        return redirect("/")
    report = db.execute(
        "SELECT id FROM user_reports WHERE id = ?",
        report_id,
    )
    if not report:
        flash("Signalement introuvable.", "danger")
        return redirect("/moderation")
    db.execute(
        "UPDATE user_reports SET resolved = 1 WHERE id = ?",
        report_id,
    )
    flash("Signalement supprimé.", "success")
    return redirect("/moderation")




@app.route("/toggle_watchlist/<int:anime_id>", methods=["POST"])
@login_required
def toggle_watchlist(anime_id):
    """Add or remove an anime from the user's watchlist"""
    try:
        user = db.execute("SELECT watchlist FROM users WHERE id = ?", session["user_id"])
    except Exception:
        db.execute("ALTER TABLE users ADD COLUMN watchlist TEXT DEFAULT ''")
        db.execute("ALTER TABLE users ADD COLUMN likes TEXT DEFAULT ''")
        db.execute("ALTER TABLE users ADD COLUMN dislikes TEXT DEFAULT ''")
        user = db.execute("SELECT watchlist FROM users WHERE id = ?", session["user_id"])

    current_watchlist = user[0].get("watchlist", "") if user else ""
    current_watchlist = current_watchlist or ""
    watchlist_ids = [item.strip() for item in current_watchlist.split(",") if item.strip()]

    str_id = str(anime_id)
    if str_id in watchlist_ids:
        watchlist_ids.remove(str_id)
        flash("Retiré de votre liste « À voir » !", "success")
    else:
        watchlist_ids.append(str_id)
        flash("Ajouté à votre liste « À voir » !", "success")

    new_watchlist = ", ".join(watchlist_ids)
    db.execute("UPDATE users SET watchlist = ? WHERE id = ?", new_watchlist, session["user_id"])

    return redirect(request.referrer or "/catalog")


@app.route("/toggle_watched/<int:anime_id>", methods=["POST"])
@login_required
def toggle_watched(anime_id):
    """Add or remove an anime from the user's already watched list"""
    try:
        user = db.execute("SELECT watched FROM users WHERE id = ?", session["user_id"])
    except Exception:
        db.execute("ALTER TABLE users ADD COLUMN watched TEXT DEFAULT ''")
        db.execute("ALTER TABLE users ADD COLUMN likes TEXT DEFAULT ''")
        db.execute("ALTER TABLE users ADD COLUMN dislikes TEXT DEFAULT ''")
        user = db.execute("SELECT watched FROM users WHERE id = ?", session["user_id"])

    current_watched = user[0].get("watched", "") if user else ""
    current_watched = current_watched or ""

    watched_ids = [item.strip() for item in current_watched.split(",") if item.strip()]

    str_id = str(anime_id)
    if str_id in watched_ids:
        watched_ids.remove(str_id)
        flash("Retiré de votre liste des anime vus !", "info")
    else:
        watched_ids.append(str_id)
        flash("Marqué comme déjà vu !", "success")

    new_watched = ", ".join(watched_ids)
    db.execute("UPDATE users SET watched = ? WHERE id = ?", new_watched, session["user_id"])

    return redirect(request.referrer or "/catalog")


@app.route("/change_password", methods=["POST"])
@login_required
def change_password():
    """Allow user to change their password"""
    is_english = session.get("language") == "en"
    old_password = request.form.get("old_password")
    new_password = request.form.get("new_password")
    confirmation = request.form.get("confirmation")

    if not old_password or not new_password or not confirmation:
        flash("All password fields are required." if is_english else "Tous les champs du mot de passe sont requis.", "danger")
        return redirect("/account")

    if new_password != confirmation:
        flash("The new passwords must match." if is_english else "Les nouveaux mots de passe doivent être identiques.", "danger")
        return redirect("/account")

    user = db.execute("SELECT * FROM users WHERE id = ?", session["user_id"])
    if not check_password_hash(user[0]["password"], old_password):
        flash("Current password is incorrect." if is_english else "Mot de passe actuel incorrect.", "danger")
        return redirect("/account")

    hashed_password = generate_password_hash(new_password)
    db.execute("UPDATE users SET password = ? WHERE id = ?", hashed_password, session["user_id"])

    flash("Password updated!" if is_english else "Mot de passe mis à jour !", "success")
    return redirect("/account")


@app.route("/change_language", methods=["POST"])
def change_language():
    language = request.form.get("language")
    if language in LANGUAGE_LABELS:
        session["language"] = language
    return redirect(request.referrer or "/")


@app.route("/change_theme", methods=["POST"])
@login_required
def change_theme():
    """Allow user to change the webapp video wallpaper theme"""
    is_english = session.get("language") == "en"
    theme = request.form.get("theme")

    if theme in ALLOWED_THEMES:
        user = db.execute("SELECT age FROM users WHERE id = ?", session["user_id"])
        if theme in ECCHI_THEMES and (not user or not has_adult_hentai_access(user[0])):
            flash("These Ecchi wallpapers are restricted to adult accounts." if is_english else "Ces fonds d’écran Ecchi sont réservés aux comptes majeurs.", "warning")
            return redirect("/account")
        if theme in BASE_THEMES:
            session.pop("mature_themes_enabled", None)
        session["theme"] = theme
        try:
            db.execute("UPDATE users SET theme = ? WHERE id = ?", theme, session["user_id"])
        except Exception:
            db.execute("ALTER TABLE users ADD COLUMN theme TEXT DEFAULT 'luffy'")
            db.execute("UPDATE users SET theme = ? WHERE id = ?", theme, session["user_id"])
        flash("Theme updated!" if is_english else "Thème mis à jour !", "success")

    return redirect("/account")


@app.route("/uploads")
@login_required
def uploads():
    """Serve the wallpaper selected by the logged-in user."""
    name = session.get("wallpaper")
    if not name:
        return redirect("/account")

    # Only serve safe image/video filenames from the shared upload folder.
    if not allowed_file(name) or os.path.basename(name) != name:
        session.pop("wallpaper", None)
        return redirect("/account")

    return send_from_directory(app.config["UPLOAD_FOLDER"], name)


@app.route("/shared_wallpaper/<int:wallpaper_id>")
@login_required
def shared_wallpaper_file(wallpaper_id):
    """Serve a shared gallery wallpaper preview to signed-in users."""
    rows = db.execute("SELECT filename FROM shared_wallpapers WHERE id = ?", wallpaper_id)
    if not rows:
        return "Not found", 404
    name = rows[0]["filename"]
    if os.path.basename(name) != name or not allowed_file(name):
        return "Not found", 404
    return send_from_directory(app.config["UPLOAD_FOLDER"], name)


@app.route("/set_wallpaper", methods=["POST"])
@login_required
def set_wallpaper():
    """Upload a custom live/static wallpaper and make it the active theme."""
    is_english = session.get("language") == "en"
    file = request.files.get("wallpaper")

    if not file or file.filename == "":
        flash("Choose an image or video to upload." if is_english else "Veuillez choisir une image ou une vidéo à importer.", "danger")
        return redirect("/account")

    ext = file.filename.rsplit(".", 1)[1].lower() if "." in file.filename else ""
    if ext not in ALLOWED_EXTENSIONS:
        flash("Unsupported file type. Use JPG, PNG, or MP4." if is_english else "Format de fichier non pris en charge. Utilisez JPG, PNG ou MP4.", "danger")
        return redirect("/account")

    filename = f"{uuid.uuid4().hex}.{ext}"
    file.save(os.path.join(app.config["UPLOAD_FOLDER"], filename))
    title = secure_filename(os.path.basename(file.filename)) or filename
    db.execute(
        "INSERT INTO shared_wallpapers (filename, title, uploader_id) VALUES (?, ?, ?)",
        filename, title, session["user_id"],
    )

    # Persist + make active
    session["theme"] = "custom"
    session["wallpaper"] = filename
    session["theme_synced_at"] = time.time()
    try:
        db.execute("UPDATE users SET wallpaper = ?, theme = ? WHERE id = ?",
                   filename, "custom", session["user_id"])
    except Exception:
        db.execute("ALTER TABLE users ADD COLUMN wallpaper TEXT DEFAULT ''")
        db.execute("ALTER TABLE users ADD COLUMN theme TEXT DEFAULT 'luffy'")
        db.execute("UPDATE users SET wallpaper = ?, theme = ? WHERE id = ?",
                   filename, "custom", session["user_id"])

    flash("Custom wallpaper saved! Refresh the page to display it." if is_english else "Fond d’écran personnalisé enregistré ! Actualisez la page pour l’afficher.", "success")
    return redirect("/account")


@app.route("/select_wallpaper/<int:wallpaper_id>", methods=["POST"])
@login_required
def select_shared_wallpaper(wallpaper_id):
    """Apply any wallpaper uploaded to the gallery to the current account."""
    is_english = session.get("language") == "en"
    rows = db.execute("SELECT filename FROM shared_wallpapers WHERE id = ?", wallpaper_id)
    if not rows:
        flash("Wallpaper introuvable." if not is_english else "Wallpaper not found.", "danger")
        return redirect("/account")
    filename = rows[0]["filename"]
    if (os.path.basename(filename) != filename or not allowed_file(filename)
            or not os.path.isfile(os.path.join(UPLOAD_FOLDER, filename))):
        flash("Ce fond d’écran n’est plus disponible." if not is_english else "This wallpaper is no longer available.", "danger")
        return redirect("/account")
    db.execute("UPDATE users SET wallpaper = ?, theme = 'custom' WHERE id = ?", filename, session["user_id"])
    session["wallpaper"] = filename
    session["theme"] = "custom"
    session["theme_synced_at"] = time.time()
    flash("Wallpaper applied!" if is_english else "Fond d’écran appliqué !", "success")
    return redirect("/account")


@app.route("/login", methods=["GET", "POST"])
def login():
    """Log user in"""
    language = session.get("language", "fr")
    session.clear()
    session["language"] = language
    if request.method == "POST":
        username = request.form.get("username")
        password = request.form.get("password")

        if not username or not password:
            flash("Le nom d’utilisateur et le mot de passe sont requis.", "danger")
            return render_template("login.html")

        rows = db.execute("SELECT * FROM users WHERE username = ?", username)
        if len(rows) != 1 or not check_password_hash(rows[0]["password"], password):
            flash("Nom d’utilisateur ou mot de passe incorrect.", "danger")
            return render_template("login.html")
        if rows[0].get("banned"):
            session.clear()
            session["banned_user_id"] = rows[0]["id"]
            session["ban_reason"] = rows[0].get("ban_reason") or "Votre compte enfreint les règles de la communauté."
            return redirect("/banned")
        try:
            account_age = int(rows[0].get("age"))
        except (TypeError, ValueError):
            account_age = 18
        if account_age < 0:
            flash("L’âge enregistré sur le compte est invalide.", "danger")
            return render_template("login.html")

        session["user_id"] = rows[0]["id"]
        session["theme"] = rows[0].get("theme", "luffy") or "luffy"
        return redirect("/")

    return render_template("login.html")


@app.route("/logout")
def logout():
    """Log user out"""
    session.clear()
    return redirect("/")


@app.route("/account/delete", methods=["POST"])
@login_required
def delete_account():
    is_english = session.get("language") == "en"
    password = request.form.get("password", "")
    user = db.execute(
        "SELECT id, password FROM users WHERE id = ?",
        session["user_id"],
    )
    if not user or not check_password_hash(user[0]["password"], password):
        flash("Incorrect password. Your account was not deleted." if is_english else "Mot de passe incorrect. Votre compte n’a pas été supprimé.", "danger")
        return redirect("/account")

    user_id = session["user_id"]
    with sqlite3.connect(DB_PATH) as connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(
            """
            DELETE FROM comment_reactions
            WHERE user_id = ? OR comment_id IN (
                SELECT id FROM anime_comments WHERE user_id = ?
            )
            """,
            (user_id, user_id),
        )
        connection.execute(
            """
            DELETE FROM comment_reactions
            WHERE comment_id IN (SELECT id FROM fanart_comments WHERE user_id = ?)
            """,
            (user_id,),
        )
        connection.execute("DELETE FROM anime_comments WHERE user_id = ?", (user_id,))
        connection.execute("DELETE FROM fanart_comments WHERE user_id = ?", (user_id,))
        connection.execute(
            "DELETE FROM notifications WHERE user_id = ? OR actor_id = ?", (user_id, user_id)
        )
        connection.execute(
            "DELETE FROM messages WHERE sender_id = ? OR receiver_id = ?", (user_id, user_id)
        )
        connection.execute(
            """
            DELETE FROM friendships
            WHERE requester_id = ? OR receiver_id = ?
            """,
            (user_id, user_id),
        )
        connection.execute("DELETE FROM anime_claims WHERE user_id = ?", (user_id,))
        connection.execute("DELETE FROM debate_messages WHERE user_id = ?", (user_id,))
        connection.execute("DELETE FROM debates WHERE creator_id = ?", (user_id,))
        connection.execute("DELETE FROM fanarts WHERE user_id = ?", (user_id,))
        connection.execute("DELETE FROM users WHERE id = ?", (user_id,))
        connection.commit()

    session.clear()
    flash("Your account has been deleted." if is_english else "Votre compte a été supprimé.", "success")
    return redirect("/")


@app.route("/register", methods=["GET", "POST"])
def register():
    """Register user"""
    if request.method == "POST":
        username = request.form.get("username")
        password = request.form.get("password")
        confirmation = request.form.get("confirmation")
        birthdate_str = request.form.get("age")

        if not username or not password or not confirmation or not birthdate_str:
            flash("Tous les champs sont requis.", "danger")
            return render_template("register.html")
        if password != confirmation:
            flash("Les mots de passe doivent être identiques.", "danger")
            return render_template("register.html")

        try:
            birth_date = datetime.strptime(birthdate_str, "%Y-%m-%d")
            today = datetime.today()
            age_int = today.year - birth_date.year - ((today.month, today.day) < (birth_date.month, birth_date.day))
        except ValueError:
            flash("Format de date de naissance invalide.", "danger")
            return render_template("register.html")
        if birth_date > today:
            flash("La date de naissance ne peut pas être dans le futur.", "danger")
            return render_template("register.html")
        if age_int < 0:
            flash("L’âge calculé à partir de la date de naissance est invalide.", "danger")
            return render_template("register.html")

        hashed_password = generate_password_hash(password)

        try:
            new_user = db.execute(
                "INSERT INTO users (username, password, age, birthdate, watchlist, watched, theme, role) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                username,
                hashed_password,
                age_int,
                birth_date.strftime("%Y-%m-%d"),
                "",
                "",
                "luffy",
                "Kohai",
            )
        except ValueError:
            flash("Ce nom d’utilisateur est déjà utilisé.", "danger")
            return render_template("register.html")

        session["user_id"] = new_user
        session["theme"] = "luffy"
        return redirect("/")

    return render_template("register.html")
