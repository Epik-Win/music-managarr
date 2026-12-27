#!/usr/bin/env python3
from __future__ import annotations
"""
🤖 MUSIC AI DISCORD BOT
Multi-user Discord bot for music requests, metadata fixes, and status queries.

Features:
  - Request songs to download (linked to specific user library)
  - Fix metadata for existing tracks
  - Query system status and statistics
  - Multi-user aware (dynamically loads users from environment)
  - Request tracking and history
"""

import os
import sys
import logging
import asyncio
import cycle_schedule
import cycle_status
import geo_relay
import json
import re
import warnings
import socket
import subprocess
# Suppress DeprecationWarning coming from 'discord.player' importing stdlib 'audioop'
warnings.filterwarnings("ignore", category=DeprecationWarning, message=".*audioop.*")
from datetime import datetime, timedelta, timezone
from typing import Optional, Dict, List, Tuple
from pathlib import Path
import time
import shutil
import tempfile

import discord
from discord.ext import commands, tasks
from discord import app_commands
import aiohttp

# Import Plex for library refresh
try:
    from plexapi.server import PlexServer
    PLEX_AVAILABLE = True
except ImportError:
    PLEX_AVAILABLE = False


# Configure logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

# Global cleanup coordination state
# When a cleanup is running, `CLEANUP_RUNNING` is True and `CLEANUP_OWNER`
# contains the plex username. Any incoming requests in the music channel will
# be rejected with an error message that is tracked in
# `PENDING_REJECTION_MESSAGES` so we can delete them when the cleanup finishes.
CLEANUP_RUNNING = False
CLEANUP_OWNER: Optional[str] = None
# List[discord.Message] of bot-sent rejection messages to delete later
PENDING_REJECTION_MESSAGES: List[discord.Message] = []
PENDING_REJECTION_LOCK = asyncio.Lock()
# Import link extractor for YouTube/TikTok
try:
    from link_extractor import extract_link_metadata, extract_urls_from_text, link_site, parse_primary_artist
except ImportError:
    logger.warning("⚠️ link_extractor module not found; music_requests link extraction disabled")
    extract_link_metadata = None
    extract_urls_from_text = None

# Import downloader manager for lock-based immediate downloads
try:
    from downloader_manager import get_downloader_lock, get_downloader
except ImportError:
    logger.warning("⚠️ downloader_manager not available - immediate downloads disabled")
    get_downloader_lock = None
    get_downloader = None

# ═══════════════════════════════════════════════════════════════════════════════
# Helper: Plex connection helpers
# ═══════════════════════════════════════════════════════════════════════════════

# ═══════════════════════════════════════════════════════════════════════════════
# CONFIGURATION
# ═══════════════════════════════════════════════════════════════════════════════

DISCORD_BOT_TOKEN = os.getenv('DISCORD_BOT_TOKEN', '')
MUSIC_BASE_DIR = os.getenv('MUSIC_BASE_DIR', '/music')
DATA_DIR = os.getenv('DATA_DIR', '/app/data')  # Must be absolute path for database lookups
# Main channel for all bot output: errors, cycle summaries, and music request confirmations
# Can be specified as numeric ID or as a channel name (e.g., 'music_requests')
_DISCORD_MAIN_CHANNEL_RAW = os.getenv('DISCORD_MAIN_CHANNEL', '').strip()

PROCESS_ROLE = os.getenv('PROCESS_ROLE', os.getenv('APP_USER_NAME', 'discord_bot'))
DISCORD_MAIN_CHANNEL = None
DISCORD_MAIN_CHANNEL_NAME = None
if _DISCORD_MAIN_CHANNEL_RAW:
    try:
        DISCORD_MAIN_CHANNEL = int(_DISCORD_MAIN_CHANNEL_RAW)
    except ValueError:
        DISCORD_MAIN_CHANNEL_NAME = _DISCORD_MAIN_CHANNEL_RAW

REQUESTS_DB = os.path.join(DATA_DIR, 'discord_requests.json')

import album_match
import arl_auto
import request_history
import users as _users
import wrapped
import wrapped_site
from paths import host_to_container as convert_host_path_to_container_path

# Discord handle -> Plex username, admin first. Loaded from the Wizarr file.
DISCORD_TO_PLEX_MAPPING: dict = {}
DISCORD_TO_PLEX_MAPPING_ADMIN = os.getenv('DISCORD_TO_PLEX_MAPPING_ADMIN', '').strip()
# Public address of the ARL refresh page (arl_server.py), linked in the admin's alert.
ARL_PUBLIC_URL = os.getenv('ARL_PUBLIC_URL', '').strip().rstrip('/')
WIZARR_MAPPING_FILE = _users.mapping_file_path()

# Plex username -> library sub-folder. Every user shares the single library,
# so each maps to '' (the root of MUSIC_BASE_DIR).
USER_MAPPING: dict = {}


def _parse_admin_override(admin_override: str):
    return _users.parse_admin_override(admin_override)


def _load_mapping_from_file(path: str):
    return _users.load_wizarr_mapping(path)


def reload_wizarr_mapping():
    """Reload DISCORD_TO_PLEX_MAPPING from the Wizarr file.

    Returns True if a mapping was loaded, False if the file is missing/empty,
    or None if DISCORD_TO_PLEX_MAPPING_ADMIN matches nothing in the file.
    """
    global DISCORD_TO_PLEX_MAPPING, USER_MAPPING
    mapping = _users.load_wizarr_mapping(WIZARR_MAPPING_FILE)
    if mapping is None:
        return None
    if mapping:
        DISCORD_TO_PLEX_MAPPING = mapping
        USER_MAPPING = {plex: '' for plex in mapping.values()}
        logger.info(f"🎵 Loaded Discord->Plex mapping from {WIZARR_MAPPING_FILE}: {DISCORD_TO_PLEX_MAPPING}")
        return True
    return False


if reload_wizarr_mapping() is None:
    logger.error(
        "❌ Wizarr mapping file contains an invalid DISCORD_TO_PLEX_MAPPING_ADMIN override. "
        "Please fix plex_invite_targets.json or DISCORD_TO_PLEX_MAPPING_ADMIN."
    )
    sys.exit(1)
if not DISCORD_TO_PLEX_MAPPING:
    logger.info("🎵 No Discord->Plex mapping loaded at import time")


def _canonical_cycle_user(user: str | None) -> str:
    """Normalize a cycle user to a canonical Plex username for status tracking."""
    return _users.canonical_plex_user(user, DISCORD_TO_PLEX_MAPPING)


def _get_known_cycle_users() -> list[str]:
    """All Plex usernames the status report should account for."""
    users = {u for u in DISCORD_TO_PLEX_MAPPING.values() if u}
    users.update(_canonical_cycle_user(u) for u in cycle_status.records(DATA_DIR) if u)
    return sorted(u for u in users if u)


def infer_plex_user_index(plex_user: str) -> int:
    """Index of a Plex user in the mapping (admin is 0)."""
    return _users.plex_user_index(plex_user, DISCORD_TO_PLEX_MAPPING)

# Onboarding messages are left to other tools; on member join MusicAI only
# reloads the Wizarr mapping so its Discord->Plex mapping stays current.


async def block_interaction_if_cleanup(interaction: discord.Interaction) -> bool:
    """True (after telling the user, privately) when a download cycle or a
    library cleanup is running and the interaction must wait."""
    try:
        _block_reason = None
        if CYCLE_RUNNING:
            _block_reason = (
                f"⏳ A download cycle is currently running for **{CYCLE_USER or 'the system'}**. "
                "Song requests are temporarily blocked until the cycle completes."
            )
        elif CLEANUP_RUNNING:
            _block_reason = (
                f"⏳ A library cleanup is currently running for **{CLEANUP_OWNER or 'another user'}**. "
                "All new requests are temporarily blocked until cleanup finishes."
            )
        if _block_reason:
            note = _block_reason
            try:
                await interaction.response.send_message(note, ephemeral=True)
            except Exception:
                # Already deferred: the followup is private too.
                try:
                    await interaction.followup.send(note, ephemeral=True)
                except Exception:
                    pass
            return True
    except Exception:
        logger.debug("Error while blocking interaction due to cleanup")
    return False

# Store request history
REQUEST_HISTORY: Dict[str, List[Dict]] = {}

# Counters for Discord image-based metadata fixes (updated by bot at runtime).
# Separate from the Plex 'Fix Metadata' playlist, which fix_metadata_daemon.py
# processes daily.
METADATA_FIXES_PROCESSED = 0
METADATA_FIX_ERRORS = 0


def normalize_artist(artist: str) -> str:
    """Normalize an artist string by keeping only the primary artist.

    Splits on common delimiters like `;`, `/`, and `,` and removes any
    trailing feature sections like "feat." or "ft.". Returns the first
    artist, stripped.
    """
    if not artist:
        return artist
    try:
        # Split on common multi-artist delimiters and take the first part
        parts = re.split(r"\s*[;/,]\s*", artist)
        primary = parts[0].strip()

        # Remove feature annotations (e.g., "Artist X feat. Y")
        primary = re.split(r"\s+(?:feat\.?|featuring|ft\.?|&|and)\b", primary, flags=re.IGNORECASE)[0].strip()

        # Strip surrounding quotes and excessive whitespace
        primary = primary.strip('"\'')
        return primary
    except Exception:
        return artist


def sanitize_filename(name: str) -> str:
    """Make a simple filesystem-safe filename from a title or artist.

    Minimal sanitization: replace path separators and control characters,
    collapse repeated whitespace, and strip leading/trailing whitespace.
    """
    if not name:
        return name
    try:
        # Replace path separators and other problematic chars
        s = name.replace('/', '-').replace('\\', '-').replace(':', ' - ')
        # Remove null bytes and control characters
        s = re.sub(r'[\x00-\x1f]', '', s)
        # Collapse multiple spaces
        s = re.sub(r'\s+', ' ', s).strip()
        return s
    except Exception:
        return name



# ═══════════════════════════════════════════════════════════════════════════════
# UTILITIES
# ═══════════════════════════════════════════════════════════════════════════════

def load_request_history():
    """Load request history from disk."""
    global REQUEST_HISTORY
    if os.path.exists(REQUESTS_DB):
        try:
            with open(REQUESTS_DB, 'r') as f:
                REQUEST_HISTORY = json.load(f)
                logger.info(f"📂 Loaded {len(REQUEST_HISTORY)} request histories from {REQUESTS_DB}")
        except Exception as e:
            logger.warning(f"⚠️ Could not load request history from {REQUESTS_DB}: {e}")
            REQUEST_HISTORY = {}
    else:
        logger.debug(f"📂 Request database not found at {REQUESTS_DB}, starting fresh")
        REQUEST_HISTORY = {}

def get_user_library(username: str) -> Optional[str]:
    """Get music library path for user.

    Checks the normal MUSIC_BASE_DIR first, but will prefer a user dir under
    DATA_DIR (used by tests and some deployments) if it exists.
    
    Accepts either a folder name (from USER_MAPPING keys/values) or a Plex username.
    For unified library mode (empty folder name), returns MUSIC_BASE_DIR.
    """
    # First, try direct lookup in USER_MAPPING
    if username in USER_MAPPING:
        folder = USER_MAPPING[username]
    else:
        folder = None

    # If not found, try to find the folder by matching Plex username
    # (a Plex username given instead of a Discord handle)
    if folder is None:
        if username in USER_MAPPING.values():
            folder = username
        else:
            logger.warning(f"⚠️ Unknown user: {username}")
            return None

    # Handle unified library mode (empty folder name)
    if not folder or folder == "":
        logger.debug(f"📁 Unified library mode for '{username}', using MUSIC_BASE_DIR: {MUSIC_BASE_DIR}")
        return MUSIC_BASE_DIR

    primary = os.path.join(MUSIC_BASE_DIR, folder)
    alt = os.path.join(os.environ.get('DATA_DIR', DATA_DIR), folder)
    # Prefer alt if it exists (useful for tests where DATA_DIR is tmpdir)
    if os.path.exists(alt):
        logger.debug(f"📁 Using DATA_DIR-based user library for '{username}': {alt}")
        return alt
    logger.debug(f"📁 User '{username}' library path: {primary}")
    return primary


def get_user_albums_dir(username: str) -> Optional[str]:
    """Return the user-specific albums directory for a Plex username."""
    library_root = get_user_library(username)
    if not library_root:
        return None
    return os.path.join(library_root, 'albums')


def track_request(username: str, artist: str, title: str, request_type: str, **kwargs) -> Dict:
    """Track a user request.
    
    Args:
        username: Username for tracking
        artist: Artist name
        title: Song title
        request_type: Type of request (e.g., 'download', etc.)
        **kwargs: Additional fields to store (e.g., album, extracted_metadata, etc.)
    """
    global REQUEST_HISTORY
    request_entry = {
        'artist': artist,
        'title': title,
        'type': request_type,
        'timestamp': datetime.now().isoformat(),
        'status': 'pending',
    }
    
    # Add any additional fields
    request_entry.update(kwargs)

    try:
        with request_history.editing(REQUESTS_DB) as history:
            history.setdefault(username, []).append(request_entry)
        REQUEST_HISTORY = history
    except (OSError, ValueError) as e:
        logger.error(f"❌ Could not save request history to {REQUESTS_DB}: {e}")
    logger.debug(f"📝 Tracked request for user '{username}': {artist} - {title} ({request_type})")

    return request_entry


def record_playlist_request(username: str, playlist_name: str, url: str, tracks: list,
                            downloaded_tracks: list, discord_user: str = '') -> int:
    """Every song of a playlist or album request in the request history, one
    entry each (a single request is one already): what the user asked for is
    what they sought out, and their taste reads it (taste.requested_songs).
    A downloaded song is written under the names it was filed by, with its
    file. Returns how many were recorded."""
    global REQUEST_HISTORY
    done = {(t.get('artist') or '', t.get('title') or ''): t for t in downloaded_tracks or []}
    entries = []
    for track in tracks or []:
        artist, title = track.get('artist') or '', track.get('title') or ''
        if not title:
            continue
        got = done.get((artist, title)) or next(
            (t for t in downloaded_tracks or [] if (t.get('title') or '').casefold() == title.casefold()), None)
        entries.append({
            'artist': (got or {}).get('artist') or artist, 'title': (got or {}).get('title') or title,
            'type': 'music_request_playlist_track', 'timestamp': datetime.now().isoformat(),
            'status': 'completed' if got else 'requested', 'album': track.get('album', '') or '',
            'url': url, 'discord_user': discord_user, 'playlist': playlist_name,
            'requested_artist': artist, 'requested_title': title,
            'result': f"Downloaded: {got['file']}" if got and got.get('file') else '',
        })
    if not entries:
        return 0
    try:
        with request_history.editing(REQUESTS_DB) as history:
            history.setdefault(username, []).extend(entries)
        REQUEST_HISTORY = history
    except (OSError, ValueError) as e:
        logger.error(f"❌ Could not save request history to {REQUESTS_DB}: {e}")
        return 0
    logger.info(f"📝 Recorded the {len(entries)} song(s) of '{playlist_name}' as {username}'s requests")
    return len(entries)


def record_request_outcome(username: str, entry: Dict, mode: str, result: Optional[Dict]) -> None:
    """Note how the bot's own attempt went, so the history still says what
    happened once the logs are gone. A failed attempt stays pending: the next
    cycle tries it again."""
    global REQUEST_HISTORY
    details = result if isinstance(result, dict) else {}
    if mode == 'immediate':
        fields = {'status': 'completed', 'result': f"Downloaded: {details.get('file_path')}"}
    elif mode == 'existing':
        fields = {'status': 'completed', 'result': f"Already in the library: {details.get('file_path')}"}
    elif details.get('error'):
        fields = {'result': f"Attempt failed, will retry next cycle: {details['error']}"}
    else:
        fields = {'result': 'Queued for the next cycle'}
    try:
        REQUEST_HISTORY = request_history.update(REQUESTS_DB, username, entry, **fields)
    except (OSError, ValueError) as e:
        logger.error(f"❌ Could not save request history to {REQUESTS_DB}: {e}")


async def try_immediate_download(plex_user: str, artist: str, title: str, album: str, url: str, source: str,
                                 request_context: str = None, discord_user: str = None, pick: bool = False):
    """Try to acquire the singleton downloader lock and download immediately.

    A Discord request should only queue while an app.py cycle is actively using
    the shared downloader. Once the cycle has stopped, the bot is allowed to
    access the managed singleton via downloader_manager.py and perform the
    immediate download itself.

    Returns a 3-tuple: (success: bool, mode: str, result: dict or None)
    mode can be: 'immediate' (downloaded), 'existing' (file already existed),
    'queue' (queued), 'lock_timeout', etc. The result is the dict returned by
    `downloader.download_track` when available. When the AI is unsure which
    search result is the song, `discord_user` is asked in their thread
    (request_choice). A `pick` is MusicAI's own: a result that is only a guess
    is never taken (downloader.picking).
    """
    if not get_downloader_lock or not get_downloader:
        logger.debug("Downloader manager not available, cannot attempt immediate download")
        return False, "queue", None


    # If an app.py download cycle is running, do not steal the singleton
    # downloader. In that case queueing is the correct behavior.
    if CYCLE_RUNNING or _any_cycle_running_file():
        logger.info(f"Download cycle in progress — queuing {artist} - {title} for next cycle")
        return False, "queue", None

    # The bot process uses the downloader_manager singleton when no cycle is
    # active, so a request is downloaded right away by the same code a cycle
    # uses, instead of waiting in the queue for the next cycle.
    target_dir = get_user_albums_dir(plex_user) or os.environ.get('ALBUM_DIR')
    user_index = infer_plex_user_index(plex_user)
    logger.info(
        f"Attempting immediate download via downloader_manager for {artist} - {title} "
        f"(user={plex_user}, target_dir={target_dir}, user_index={user_index}, role={PROCESS_ROLE})"
    )

    try:
        # Use async_acquire so we never block the event loop / Discord heartbeat.
        lock = get_downloader_lock()
        if not await lock.async_acquire(timeout=30):
            logger.warning(f"Could not acquire downloader lock after 30s timeout")
            return False, "lock_timeout", None
        
        logger.info(f"🔓 Acquired downloader lock - attempting immediate download for {artist} - {title}")
        
        try:
            # Try to get the downloader singleton (should be initialized by app.py by now)
            try:
                downloader = get_downloader()
            except Exception as e:
                logger.debug(f"Downloader not initialized yet: {e}")
                return False, "queue", None
            
            if not downloader:
                logger.debug("Downloader is None (not initialized by app.py yet)")
                return False, "queue", None
            
            # Attempt to download the track
            logger.info(f"📥 Starting immediate download: {artist} - {title}")
            try:
                # Run the blocking download in a thread pool to avoid blocking the event loop
                import concurrent.futures
                loop = asyncio.get_event_loop()
                import contextlib
                import request_choice
                from downloader import picking

                def download_asking(*args):
                    with request_choice.asking(discord_user) as requester, (picking() if pick else contextlib.nullcontext()):
                        result = downloader.download_track(*args)
                        if requester is not None and requester.notes and isinstance(result, dict):
                            result['choices'] = list(requester.notes)
                        return result

                with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
                    result = await loop.run_in_executor(
                        executor,
                        download_asking,
                        artist,
                        title,
                        album,
                        url,
                        f'music_request_{source}',
                        plex_user,
                        target_dir,
                        user_index,
                        request_context,
                    )
                
                if result and result.get('success'):
                    logger.info(f"✅ Immediate download succeeded: {artist} - {title}")
                    # An explicit request wins over an earlier dislike or deletion:
                    # left on a blacklist, the song would be purged by the next cycle.
                    try:
                        import library_review
                        if library_review.unblacklist(title, artist):
                            logger.info(f"   🔓 Requested again, off the blacklist: {artist} - {title}")
                    except Exception as exc:
                        logger.warning(f"Could not take {artist} - {title} off the blacklist: {exc}")
                    logger.info(f"   📁 File: {result.get('file_path')}")
                    logger.info(f"   🛠️ Tool: {result.get('download_tool')}")
                    logger.info(f"   📊 Metadata: {result.get('metadata', {}).get('source')}")

                    # Refresh Plex library
                    try:
                        await refresh_plex_library(plex_user)
                    except Exception as e:
                        logger.debug(f"Plex refresh failed: {e}")

                    # If downloader indicated the track already existed and no download/tool was used,
                    # return a special mode so callers can announce that no download was performed.
                    download_tool = result.get('download_tool')
                    metadata_src = result.get('metadata', {}).get('source') if result.get('metadata') else None
                    if download_tool == 'none' and metadata_src == 'existing':
                        return True, "existing", result

                    return True, "immediate", result
                else:
                    error_msg = result.get('error', 'Unknown error') if result else 'No result returned'
                    logger.warning(f"⚠️ Immediate download failed: {error_msg}")
                    return False, "queue", result
            
            except Exception as e:
                logger.warning(f"⚠️ Download error: {e}", exc_info=True)
                return False, "queue", {'success': False, 'error': str(e)}
        
        finally:
            # Always release the lock
            try:
                lock.release()
                logger.debug(f"🔒 Released downloader lock")
            except Exception as e:
                logger.debug(f"Error releasing lock: {e}")
    
    except Exception as e:
        logger.debug(f"Exception during immediate download attempt: {e}")
        return False, "queue", None


async def try_lidarr_playlist_download(playlist_name: str, tracks: list) -> tuple[bool, Optional[dict]]:
    """Start a whole-album Lidarr search when a playlist matches an album."""
    try:
        from lidarr_catalog import lidarr_instances
        instances = lidarr_instances()
        if not instances:
            return False, None

        from downloader import LidarrClient
        client = LidarrClient(*instances[0])
        match = await asyncio.to_thread(client.find_album_for_playlist, playlist_name, tracks)
        if not match:
            logger.info(f"📋 Playlist '{playlist_name}' did not match a Lidarr album")
            return False, None

        started = await asyncio.to_thread(client.download_album, match['artist'], match['album'])
        if started:
            logger.info(
                f"✅ Lidarr whole-album search started: {match['artist']} - {match['album']}"
            )
            return True, match
    except Exception as exc:
        logger.warning(f"Could not try Lidarr playlist album download: {exc}")
    return False, None


async def _resolve_configured_channel(channel_id=None, channel_name=None):
    """Resolve a channel by numeric ID or by name across guilds.

    Returns a channel object or None if it cannot be resolved yet.
    """
    if not bot:
        return None
    resolved = None
    if channel_id:
        try:
            resolved = bot.get_channel(channel_id)
            if resolved:
                logger.debug(f"Resolved Discord main channel by ID: {channel_id} -> {resolved.name} ({resolved.id})")
                return resolved
        except Exception as e:
            logger.debug(f"Could not resolve Discord channel by ID {channel_id}: {e}")

        try:
            resolved = await bot.fetch_channel(channel_id)
            if resolved:
                logger.debug(f"Fetched Discord main channel by ID: {channel_id} -> {resolved.name} ({resolved.id})")
                return resolved
        except discord.NotFound:
            logger.debug(f"Discord channel ID {channel_id} was not found via fetch_channel")
        except discord.Forbidden:
            logger.debug(f"Discord channel ID {channel_id} is forbidden to fetch")
        except Exception as e:
            logger.debug(f"Could not fetch Discord channel by ID {channel_id}: {e}")
    if channel_name:
        try:
            normalized_name = channel_name.strip().lstrip('#').lower()
            for ch in bot.get_all_channels():
                if hasattr(ch, 'name') and ch.name and ch.name.lower() == normalized_name:
                    logger.debug(
                        f"Resolved Discord main channel by name: {channel_name} -> {ch.name} ({getattr(ch, 'id', 'unknown')}) in guild {getattr(getattr(ch, 'guild', None), 'name', 'unknown')}"
                    )
                    return ch
        except Exception as e:
            logger.debug(f"Could not resolve Discord channel by name {channel_name}: {e}")
    logger.warning(f"Unable to resolve Discord main channel (ID: {channel_id}, name: {channel_name}). Ensure the bot has access to the guild/channel and the channel name is exact.")
    return None


async def send_error_to_discord(error_message: str, delete_after: int = 300):
    """Tell the admin about an error, privately (see _send_private_admin_message)."""
    if len(error_message) > 1900:
        error_message = error_message[:1900] + "..."
    await _send_private_admin_message(f"❌ **Error**\n```\n{error_message}\n```")


def count_user_tracks(username: str) -> Tuple[int, int, int]:
    """(new, all, soon to go) songs in the user's library. Every song lives
    in albums/; which are new or soon to go library_state keeps, as symlinks
    outside the library.

    Supports both per-user and unified library structures:
    - Per-user: MUSIC_BASE_DIR/{user folder}/albums
    - Unified: MUSIC_BASE_DIR/albums
    """
    import library_state
    user_folder = USER_MAPPING.get(username)
    if not user_folder:
        if username in USER_MAPPING.values():
            user_folder = username
        else:
            logger.warning(f"⚠️ User '{username}' not found in USER_MAPPING, checking unified library")
            user_folder = None
    albums_dir = os.path.join(MUSIC_BASE_DIR, user_folder, 'albums') if user_folder \
        else os.path.join(MUSIC_BASE_DIR, 'albums')
    songs = new = soon_to_go = 0
    try:
        for root, dirs, files in os.walk(albums_dir):
            songs += sum(1 for f in files if f.lower().endswith(library_state.AUDIO_EXTENSIONS))
        states = library_state.counts()
        new, soon_to_go = states[library_state.PROBATION], states[library_state.SOON_TO_GO]
        logger.debug(f"📊 User '{username}' library stats: {songs} songs, {new} new, {soon_to_go} soon to go")
    except Exception as e:
        logger.error(f"❌ Error counting tracks for user '{username}': {e}")
    return new, songs, soon_to_go

def get_recent_requests(username: str, limit: int = 5) -> List[Dict]:
    """Get recent requests for user."""
    load_request_history()      # a cycle may have settled some since
    if username not in REQUEST_HISTORY:
        logger.debug(f"📝 No request history found for user '{username}'")
        return []
    
    recent = REQUEST_HISTORY[username][-limit:]
    logger.debug(f"📝 Retrieved {len(recent)} recent requests for user '{username}'")
    return recent


def music_section_name(plex_sections_env: str = None) -> str:
    """Name of the Plex music library.

    Every user shares one library. PLEX_MUSIC_SECTIONS may still list several
    colon-separated names; a "Music" entry wins, then the only distinct name.
    """
    env_sections = (plex_sections_env if plex_sections_env is not None else os.environ.get('PLEX_MUSIC_SECTIONS', '')).strip()
    sections_list = [sec.strip() for sec in env_sections.split(':') if sec.strip()]
    for section in sections_list:
        if section.lower() == 'music':
            return section
    unique_sections = list(dict.fromkeys(sections_list))
    if len(unique_sections) == 1:
        return unique_sections[0]
    return 'Music'


def find_music_section(plex):
    """The Plex artist-type library section to use, or None."""
    target = music_section_name()
    artist_sections = [sec for sec in plex.library.sections() if sec.type == 'artist']
    for sec in artist_sections:
        if sec.title == target or sec.title.lower() == 'music':
            return sec
    if artist_sections:
        if len(artist_sections) > 1:
            logger.warning(f"No Plex music library named '{target}'; using '{artist_sections[0].title}'")
        return artist_sections[0]
    return None


def label_album_tracks(tracks: list, album: dict) -> None:
    """Give a playlist's songs the album's names: its artist, its title and
    the Deezer track each song is. A song not on the album keeps its own."""
    for index, track in enumerate(tracks):
        found = album['tracks'].get(index)
        if found:
            track.update(artist=album['artist'], title=found['title'], album=album['album'],
                         deezer_track=found['id'])


def playlist_track_context(source: str, track: dict) -> str:
    """What the downloader is told about one playlist song: its own link (a
    YouTube video comes before searching SoundCloud, and is the recording
    meant) and that video's length, its album and the Deezer track it is."""
    parts = [f"source={source}_playlist"]
    if track.get('album'):
        parts.append(f"album={track['album']}")
    if track.get('url'):
        parts.append(f"url={track['url']}")
    if source == 'youtube' and track.get('duration'):
        parts.append(f"video_duration={int(track['duration'])}s")
    if track.get('deezer_track'):
        parts.append(f"deezer_track={track['deezer_track']}")
    else:
        parts += track.get('cover') or []
    return '; '.join(parts)


def playlist_matches_own_album(playlist_name: str, downloaded_tracks: list) -> bool:
    """Detect a Spotify/YouTube "playlist" that's really just an album (e.g. someone
    shared an artist's album as a playlist, named after that album) so callers can
    skip creating a redundant same-named Plex playlist — the tracks already get
    grouped as that album in the library.

    Requires most tracks (>=70%) to share one resolved album, and that album name
    to closely match the playlist name (fuzzy ratio >=0.82, ignoring case/punctuation).
    """
    albums = [t.get('album', '').strip() for t in downloaded_tracks if t.get('album', '').strip()]
    if not albums:
        return False
    common_album = max(set(albums), key=albums.count)
    consistency = albums.count(common_album) / len(downloaded_tracks)
    if consistency < 0.7:
        return False

    def _norm(s: str) -> str:
        return re.sub(r'[^a-z0-9]', '', s.lower())

    from difflib import SequenceMatcher
    ratio = SequenceMatcher(None, _norm(common_album), _norm(playlist_name)).ratio()
    return ratio >= 0.82


def requester_server(plex_url: str, plex_user: str):
    """The requester's own Plex connection: the admin's token for the admin
    (the mapping's first user), else a Home user token minted from it. None
    when it can't be had: a playlist is never made on someone else's account."""
    import plex_auth
    admin = next(iter(DISCORD_TO_PLEX_MAPPING.values()), '')
    if not plex_user or plex_user.lower() == admin.lower():
        return PlexServer(plex_url, plex_auth.admin_token())
    try:
        token = plex_auth.home_user_token(plex_url, plex_user)
    except Exception as exc:
        logger.warning(f"No Plex token for {plex_user}: {exc}")
        token = None
    return PlexServer(plex_url, token) if token else None


def _file_by_name(section, want_artist: str, want_title: str) -> Optional[str]:
    """The file of a library song found by its names (a song the library
    already had comes back from a request without a file)."""
    from difflib import SequenceMatcher
    from paths import host_to_container
    want = (want_artist or '').lower().strip()
    for track in section.searchTracks(title=want_title):
        for name in (track.grandparentTitle or '', getattr(track, 'originalTitle', '') or ''):
            name = name.lower().strip()
            if name and (name == want or SequenceMatcher(None, name, want).ratio() >= 0.85):
                return host_to_container(track.media[0].parts[0].file)
    return None


def make_request_playlist(plex_url: str, plex_user: str, playlist_name: str, downloaded_tracks: list):
    """The requester's Plex playlist for a playlist request, in its order,
    made as that user once Plex has scanned the files; songs Plex shows later
    are added in their places by the metadata daemon (playlist_keeper). When
    no connection as the requester can be had, the daemon makes it for them.
    Returns the playlist, or None when it is left to the daemon."""
    import playlist_keeper
    import plex_auth
    server = requester_server(plex_url, plex_user)
    section = find_music_section(server) if server is not None else None
    lookup = section or find_music_section(PlexServer(plex_url, plex_auth.admin_token()))
    files = []
    for t_info in downloaded_tracks:
        found = t_info.get('file')
        if not found and lookup is not None:
            try:
                found = _file_by_name(lookup, t_info['artist'], t_info['title'])
            except Exception as exc:
                logger.warning(f"  Error searching Plex for '{t_info['str']}': {exc}")
        if found:
            files.append(found)
        else:
            logger.warning(f"  ✗ Not found in Plex: {t_info['str']}")
    if section is None:
        logger.warning(f"No Plex connection as {plex_user}: the metadata daemon makes '{playlist_name}' for them")
        playlist_keeper.place_playlist(plex_user, playlist_name, files)
        return None
    playlist = playlist_keeper.make_playlist(server, section, playlist_name, files, plex_user)
    if playlist is None:
        logger.warning(f"No songs of '{playlist_name}' in Plex yet; it is made once Plex shows them")
    return playlist


async def refresh_plex_library(plex_user: str):
    """Ask Plex to rescan the shared music library after a download."""
    if not PLEX_AVAILABLE:
        logger.debug("PlexAPI not available, skipping library refresh")
        return

    plex_url = os.environ.get('PLEX_URL', '').strip()
    if not plex_url:
        logger.debug("PLEX_URL not configured, skipping refresh")
        return

    def do_refresh():
        try:
            import plex_auth
            plex = PlexServer(plex_url, plex_auth.admin_token())
            music_lib = find_music_section(plex)
            if music_lib is None:
                logger.error(f"❌ No music library found in Plex (requested by {plex_user})")
                return
            music_lib.update()
            logger.info(f"✅ Plex library refresh triggered for '{music_lib.title}'")
        except Exception as exc:
            logger.error(f"❌ Plex refresh error: {exc}", exc_info=True)

    try:
        import concurrent.futures
        loop = asyncio.get_event_loop()
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
            await loop.run_in_executor(executor, do_refresh)
    except Exception as exc:
        logger.error(f"❌ Error during Plex refresh: {exc}", exc_info=True)



# ═══════════════════════════════════════════════════════════════════════════════

# ═══════════════════════════════════════════════════════════════════════════════
# DISCORD BOT INITIALIZATION
# ═══════════════════════════════════════════════════════════════════════════════

intents = discord.Intents.default()
# Enable message content intent for reading message content
# NOTE: message_content is a PRIVILEGED intent and must be explicitly enabled 
# in the Discord Developer Portal: https://discord.com/developers/applications
# If not enabled there, comment out the line below and the bot will still work
# but won't be able to read message content from users
intents.message_content = True
intents.guilds = True
intents.guild_messages = True
intents.members = True

bot = commands.Bot(command_prefix='!', intents=intents)


@bot.event
async def on_ready():
    """Bot ready event."""
    logger.info(f"✅ Discord bot logged in as {bot.user}")
    logger.info(f"🤖 Bot is ready to receive commands in {len(bot.guilds)} guild(s)")
    # Start the ARL stale alert polling task
    try:
        if not check_arl_and_notifications.is_running():
            check_arl_and_notifications.start()
        if not check_ai_playlist_posts.is_running():
            check_ai_playlist_posts.start()
            logger.info("Started check_arl_and_notifications background task")
        if not check_wrapped.is_running():
            check_wrapped.start()
        if not keep_request_threads.is_running():
            keep_request_threads.start()
        if not follow_playlists.is_running():
            follow_playlists.start()
        import pins
        if not pins.ENABLED:
            await asyncio.to_thread(pins.give_back)        # access withdrawn before pins were switched off
        elif not pinned_music.is_running():
            pinned_music.change_interval(minutes=pins.CHECK_MINUTES)
            pinned_music.start()
        if not explore_music.is_running():
            explore_music.start()
    except Exception as _e:
        logger.warning(f"Could not start ARL check task: {_e}")

    try:
        synced = await bot.tree.sync()
        logger.info(f"Synced {len(synced)} command(s) to Discord")
        for cmd in synced:
            logger.debug(f"  ✓ {cmd.name}: {cmd.description}")
    except Exception as e:
        logger.error(f"❌ Failed to sync commands: {e}")

    # Log resolved channels for debugging when configured by name or ID
    try:
        if DISCORD_MAIN_CHANNEL or DISCORD_MAIN_CHANNEL_NAME:
            resolved = await _resolve_configured_channel(DISCORD_MAIN_CHANNEL, DISCORD_MAIN_CHANNEL_NAME)
            if resolved:
                logger.info(f"🔔 Resolved DISCORD_MAIN_CHANNEL to #{resolved.name} ({resolved.id}) in guild {resolved.guild.name}")
            else:
                logger.warning(f"⚠️ Could not resolve DISCORD_MAIN_CHANNEL (ID: {DISCORD_MAIN_CHANNEL}, name: {DISCORD_MAIN_CHANNEL_NAME}). Ensure the bot has access to the guild/channel and the name is exact.")
                try:
                    guild_info = []
                    for g in bot.guilds:
                        # report guild name and number of text channels to help debugging
                        ch_count = sum(1 for _ in g.channels if getattr(_, 'type', None) == discord.ChannelType.text or getattr(_, 'type', None) == discord.ChannelType.text)
                        guild_info.append(f"{g.name} (id={g.id}, channels={ch_count})")
                    logger.info(f"Bot is connected to guilds: {guild_info}")
                except Exception as _gerr:
                    logger.debug(f"Could not enumerate bot guilds for debug: {_gerr}")
    except Exception as e:
        logger.debug(f"Could not resolve DISCORD_MAIN_CHANNEL at startup: {e}")

    # Bring the status message and the playlist guide up to date in place. A
    # restart posts nothing new unless one of them is missing: they are only
    # posted again when a cycle starts or ends while something sits below them.
    try:
        await _refresh_cycle_status()
        logger.info("Cycle status message verified on startup")
    except Exception as _e:
        logger.warning(f"Could not verify cycle status message on startup: {_e}")

    await _tidy_requests_channel()

# ---- ARL stale alert background task ----------------------------------------
# Polls DATA_DIR/arl_alert.json every 60 s.  When app.py detects a stale ARL it
# writes this file; we read it, send one admin message, then delete the file so
# the alert is only sent once per stale event.
_ARL_ALERT_FILE       = os.path.join(DATA_DIR, 'arl_alert.json')
_ARL_STALE_FLAG       = os.path.join(DATA_DIR, 'arl_stale.flag')
_NOTIF_FILE           = os.path.join(DATA_DIR, 'discord_notifications.jsonl')  # error queue


def _any_cycle_running_file() -> bool:
    """True while any user's download cycle is running (cycle_status.py).

    Request handlers check this alongside the in-memory CYCLE_RUNNING flag so
    a cycle that started in the last few seconds is caught before the 5s poll
    loop has updated the flag.
    """
    return bool(cycle_status.running_users(DATA_DIR))

# Tracks whether we already sent the stale-ARL alert this cycle so we
# do not spam the channel if discord_bot restarts while the flag is still set.
_arl_alert_sent   = False
_arl_status_shown = None   # whether the status message shows the ARL pause (None: not drawn yet)

# Automatic ARL renewal (arl_auto, ARL_AUTO_LOGIN): while the local AI can try,
# the admin's alert waits for its outcome and is sent only when it fails.
ARL_AUTO_RETRY_SECONDS = 600            # after the AI or the gateway was unreachable
ARL_AUTO_FAILED_RETRY_SECONDS = 3 * 3600
ARL_AUTO_OUTAGE_ALERT_SECONDS = 2 * 3600
_arl_auto_task: Optional[asyncio.Task] = None
_arl_auto_next = 0.0                    # time.monotonic() of the next attempt
_arl_auto_unreachable_since: Optional[float] = None
_arl_alert_message: Optional[str] = None

# True while app.py has an active download cycle (cycle_status.py), set by
# the polling task. Checked by all request handlers to block incoming requests.
CYCLE_RUNNING: bool = False           # True if ANY user cycle is running
CYCLE_USER:    str  = ""              # comma-joined names of users with a running cycle, for messages
# The requests channel keeps two bot messages pinned at its bottom: the
# playlist guide, and under it the download-cycle status, drawn from each
# user's cycle files. They are edited in place, and posted again together
# when a cycle starts or ends while something else sits below them.
_CYCLE_STATUS_MESSAGE: Optional[discord.Message] = None
_PLAYLIST_GUIDE_MESSAGE: Optional[discord.Message] = None
_STATUS_FOOTER = "Music AI | Download Cycle Status"
_GUIDE_FOOTER = "Music AI | Playlist Guide"
_status_drawn: Optional[tuple] = None   # (embed signature, cycle states) last shown
_STATUS_LOCK = asyncio.Lock()
# Errors shown in the cycle status message: (text, shown until, as time.time();
# None for "until the bot restarts"). Each goes once its delete_after is up.
_PENDING_ERROR_MESSAGES: List[tuple] = []
_ERRORS_SHOWN = 20


def _drop_expired_errors(now: Optional[float] = None) -> bool:
    """Forget the errors whose time is up; True when one went."""
    now = time.time() if now is None else now
    kept = [(text, until) for text, until in _PENDING_ERROR_MESSAGES if until is None or until > now]
    gone = len(kept) != len(_PENDING_ERROR_MESSAGES)
    _PENDING_ERROR_MESSAGES[:] = kept[-_ERRORS_SHOWN:]
    return gone



def _resolve_admin_discord_handle() -> str | None:
    """The admin's Discord handle: DISCORD_TO_PLEX_MAPPING_ADMIN (`discord:plex`,
    or one name), matched against either side of the mapping, which says which
    name is which; else the mapping's first entry."""
    mapping = DISCORD_TO_PLEX_MAPPING or {}
    admin_discord, admin_plex = _parse_admin_override((DISCORD_TO_PLEX_MAPPING_ADMIN or '').strip())
    names = {str(n).lower() for n in (admin_discord, admin_plex) if n}
    for discord_user, plex_user in mapping.items():
        if str(discord_user).lower() in names or str(plex_user).lower() in names:
            return str(discord_user).strip()
    return admin_discord or next(iter(mapping), None)


def _member_by_account(guild, who) -> Optional[discord.Member]:
    """The member with this Discord id or username. Nicknames and display
    names are left out: anyone can take somebody else's."""
    who = str(who or '').strip()
    if guild is None or not who:
        return None
    if who.isdigit():
        member = guild.get_member(int(who))
        if member is not None:
            return member
    return next((m for m in guild.members if m.name.lower() == who.lower()), None)


def _admin_member(guild) -> Optional[discord.Member]:
    """The admin's member object in a guild (from DISCORD_TO_PLEX_MAPPING_ADMIN
    or the first mapping entry), or None."""
    return _member_by_account(guild, _resolve_admin_discord_handle())


async def _send_private_admin_message(message: str, *, embed: discord.Embed | None = None) -> bool:
    """Tell the admin something privately: in their own requests thread, so
    the requests channel itself only shows the download-cycle status (a DM
    when the thread can't be opened)."""
    if not bot:
        return False
    channel = await _requests_channel()
    guilds = [channel.guild] if channel is not None else list(bot.guilds)
    for guild in guilds:
        admin = _admin_member(guild)
        if admin is None:
            continue
        thread = await _request_thread(channel, admin) if channel is not None else None
        target = thread if thread is not None else admin
        try:
            await target.send(message or None, embed=embed)
            return True
        except Exception as exc:
            logger.warning(f"Could not send the admin a notice: {exc}")
            return False
    logger.warning("Could not find the admin's Discord account for a private notice")
    return False


async def _deliver_admin_notices() -> None:
    """Post, replace or remove the admin's notices (admin_notify.py) in the
    admin's private thread."""
    import admin_notify
    todo = admin_notify.pending()
    if not todo:
        return
    channel = await _requests_channel()
    admin = _admin_member(channel.guild) if channel is not None else None
    thread = await _request_thread(channel, admin) if admin is not None else None
    if thread is None:
        return
    for notice_id, notice in todo.items():
        try:
            if notice.get('message_id'):
                try:
                    await (await thread.fetch_message(int(notice['message_id']))).delete()
                except discord.NotFound:
                    pass
            if notice.get('resolved'):
                admin_notify.removed(notice_id)
            else:
                sent = await thread.send(notice['message'])
                admin_notify.delivered(notice_id, sent.id, notice['message'])
        except Exception as exc:
            logger.warning(f"Could not deliver the admin notice '{notice_id}': {exc}")


# -- asking a requester which song they meant (request_choice.py) --------------

_CHOICE_PREFIX = "mai-choice:"


def _option_label(option) -> str:
    return option['label'] if isinstance(option, dict) else str(option)


def _option_detail(option) -> str:
    return (option.get('detail') or '') if isinstance(option, dict) else ''


def _choice_text(question: Dict) -> str:
    escape = discord.utils.escape_markdown
    request, source = escape(question['request']), question['source']
    if question.get('cover'):
        lines = [f"🎤 **{request}** is a cover. Pick the one you want from the list, the official song first and "
                 "covers below it, and press **Select** (or pick *None of them match*)."]
    else:
        lines = [f"🤔 I couldn't tell which {source} result is **{request}**. Pick it from the list and press "
                 "**Select** (or pick *None of them match*)."]
    for i, option in enumerate(question['options']):
        detail = _option_detail(option)
        guess = "  ← my best guess" if question.get('suggestion') == i else ""
        lines.append(f"**{i + 1}.** {escape(_option_label(option))}" + (f" ({escape(detail)})" if detail else "")
                     + guess)
    minutes = max(1, int(question.get('timeout') or 0) // 60)
    fallback = question.get('fallback') or ("my best guess" if question.get('suggestion') is not None
                                            else "the closest match")
    lines.append(f"-# No answer within {minutes} min and I'll take {fallback}. This message goes away once "
                 "it's settled; the request's result says what was chosen.")
    return "\n".join(lines)


def _choice_view(question: Dict) -> discord.ui.View:
    """A drop-down of the results plus "None of them match", and a Select
    button that sends the choice back. Interactions are handled in
    on_interaction by custom id, so they keep working after a bot restart."""
    view = discord.ui.View(timeout=None)
    nxt = question.get('next_step')
    options = []
    for i, option in enumerate(question['options']):
        notes = [n for n in (_option_detail(option), "my best guess" if question.get('suggestion') == i else "") if n]
        options.append(discord.SelectOption(label=f"{i + 1}. {_option_label(option)}"[:100], value=str(i),
                                            description=" · ".join(notes)[:100] or None))
    options.append(discord.SelectOption(label="None of them match", value="next",
                                        description=f"Try {nxt} instead" if nxt else "Stop looking"))
    view.add_item(discord.ui.Select(custom_id=f"{_CHOICE_PREFIX}{question['id']}:menu",
                                    placeholder="Which one is it?", options=options))
    view.add_item(discord.ui.Button(label="Select", style=discord.ButtonStyle.success,
                                    custom_id=f"{_CHOICE_PREFIX}{question['id']}:submit"))
    return view


async def _deliver_request_choices() -> None:
    """Post the downloader's questions in the requester's private thread, and
    delete the ones nobody answered in time (the request's result says so)."""
    import request_choice
    questions = request_choice.pending()
    if not questions:
        return
    channel = await _requests_channel()
    for question in questions:
        try:
            if question['status'] == 'new':
                member = _member_by_account(channel.guild if channel else None, question['discord_user'])
                thread = await _request_thread(channel, member) if member is not None else None
                if thread is None:
                    logger.warning(f"Can't ask {question['discord_user']} which song they meant: no thread")
                    request_choice.unreachable(question['id'])
                    continue
                sent = await thread.send(f"{member.mention} " + _choice_text(question), view=_choice_view(question))
                request_choice.posted(question['id'], thread.id, sent.id)
            elif question['status'] == 'expired':
                if question.get('message_id'):
                    thread = bot.get_channel(question['thread_id']) or await bot.fetch_channel(question['thread_id'])
                    try:
                        await (await thread.fetch_message(question['message_id'])).delete()
                    except discord.NotFound:
                        pass
                request_choice.closed(question['id'])
        except Exception as exc:
            logger.warning(f"Could not deliver the question about '{question.get('request')}': {exc}")


@bot.listen('on_interaction')
async def _on_choice_button(interaction: discord.Interaction) -> None:
    """The requester (or the admin) picked from a question's list or pressed
    its Select button. Once the choice is sent back the question is deleted:
    only the request's result stays in the thread."""
    if interaction.type != discord.InteractionType.component:
        return
    custom_id = str((interaction.data or {}).get('custom_id', ''))
    if not custom_id.startswith(_CHOICE_PREFIX):
        return
    import request_choice
    question_id, _, part = custom_id[len(_CHOICE_PREFIX):].partition(':')
    question = request_choice.load(question_id)
    if question is None or question.get('status') != 'asked':
        await interaction.response.send_message("This question has already been settled.", ephemeral=True)
        await _delete_question_message(interaction)
        return
    requester = str(question['discord_user']).lower()
    if not (_is_admin(interaction) or requester in (interaction.user.name.lower(), str(interaction.user.id))):
        await interaction.response.send_message("Only the person who made the request can choose.", ephemeral=True)
        return

    if part == 'menu':
        value = ((interaction.data or {}).get('values') or [''])[0]
        choice = request_choice.NEXT if value == 'next' else int(value) if value.isdigit() else None
        if choice is None or request_choice.select(question_id, choice, interaction.user.name) is None:
            await interaction.response.send_message("That option isn't available any more.", ephemeral=True)
            return
        await interaction.response.defer()           # the pick shows in the list until Select is pressed
        return

    if part != 'submit':
        return
    choice = question.get('selected')
    if choice is None:
        await interaction.response.send_message("Pick an option from the list first, then press Select.",
                                                ephemeral=True)
        return
    if request_choice.answer(question_id, choice, interaction.user.name) is None:
        await interaction.response.send_message("This question has already been settled.", ephemeral=True)
        await _delete_question_message(interaction)
        return
    if choice == request_choice.NEXT:
        nxt = question.get('next_step')
        ack = "🙋 Got it: none of them match — " + (f"trying {nxt}." if nxt else "stopping here.")
    else:
        label = discord.utils.escape_markdown(_option_label(question['options'][choice]))
        ack = f"✅ Got it: downloading **{label}**."
    # Only the person who pressed Select sees this, and it isn't kept in the thread.
    await interaction.response.send_message(ack, ephemeral=True)
    await _delete_question_message(interaction)


async def _delete_question_message(interaction: discord.Interaction) -> None:
    try:
        await interaction.message.delete()
    except (discord.NotFound, AttributeError):
        pass
    except discord.HTTPException as exc:
        logger.warning(f"Could not delete a settled question: {exc}")


# Discord takes a thread off the channel list once it has been quiet for its
# hide time, a week at most. Setting that time again counts as activity.
_THREAD_SHOWN_MINUTES = 10080
_THREAD_QUIET = timedelta(days=5)


def _last_activity(thread) -> datetime:
    """When Discord last counted something as activity in a thread."""
    message = discord.utils.snowflake_time(thread.last_message_id or thread.id)
    return max(message, thread.archive_timestamp or message)


async def _keep_request_threads() -> None:
    """Keep every private requests thread in the channel list of the people in
    it, and the admin in all of them. Nothing is posted and nobody notified."""
    channel = await _requests_channel()
    if channel is None:
        return
    admin = _admin_member(channel.guild)
    for user_id, thread_id in _load_request_threads().items():
        try:
            thread = bot.get_channel(thread_id) or await bot.fetch_channel(thread_id)
            if thread.locked:
                continue
            if thread.archived:
                await thread.edit(archived=False)
            elif discord.utils.utcnow() - _last_activity(thread) > _THREAD_QUIET:
                await thread.edit(auto_archive_duration=4320)
                await thread.edit(auto_archive_duration=_THREAD_SHOWN_MINUTES)
            if admin is not None and str(admin.id) != user_id:
                await thread.add_user(admin)
        except Exception as exc:
            logger.warning(f"Request thread {thread_id} could not be kept in the channel list: {exc}")


@tasks.loop(hours=12)
async def keep_request_threads() -> None:
    try:
        await _keep_request_threads()
    except Exception as exc:
        logger.warning(f"Request threads not checked: {exc}")


@keep_request_threads.before_loop
async def _before_keeping_threads() -> None:
    await bot.wait_until_ready()


async def _tidy_requests_channel() -> None:
    """The requests channel shows only the download-cycle status, the
    playlist guide and the AI playlists made for everyone: requests and their replies live in private
    threads, admin notices in the admin's thread. Anything else left in the
    channel is removed."""
    channel = await _requests_channel()
    if channel is None:
        return
    keep = {getattr(_CYCLE_STATUS_MESSAGE, 'id', None), getattr(_PLAYLIST_GUIDE_MESSAGE, 'id', None)}
    if None in keep:
        for found in (await _find_existing_cycle_status_message(channel),
                      await _find_bot_message(channel, _looks_like_playlist_guide)):
            keep.add(getattr(found, 'id', None))
    keep.discard(None)
    import ai_playlist_posts
    posted = ai_playlist_posts.message_ids()          # AI playlists made for everyone stay
    try:
        removed = await channel.purge(limit=None, check=lambda m: m.id not in keep and m.id not in posted, bulk=True,
                                      reason="The requests channel only shows the download-cycle status")
        if removed:
            logger.info(f"Removed {len(removed)} old message(s) from #{channel.name}")
    except Exception as exc:
        logger.warning(f"Could not tidy #{getattr(channel, 'name', channel)}: {exc}")


async def send_arl_stale_alert(message: str) -> None:
    """Send an ARL-stale alert privately to the admin Discord user."""
    try:
        embed = discord.Embed(
            title="🔴 Deezer ARL Token Expired",
            description=message,
            color=discord.Color.red(),
        )
        embed.add_field(
            name="🔗 ARL Refresh Page",
            value=f"**{ARL_PUBLIC_URL}**" if ARL_PUBLIC_URL else "The ARL page MusicAI serves on `PORT` (set `ARL_PUBLIC_URL` to link it here).",
            inline=False,
        )
        embed.add_field(
            name="Steps",
            value=(
                "1. Open the link above\n"
                "2. Enter your Deezer email + password *(or paste ARL manually)*\n"
                "3. Enter the server passphrase (`ARL_SERVER_SECRET`)\n"
                "4. Hit submit — all paused downloads resume within 60 s"
            ),
            inline=False,
        )
        embed.set_footer(text="Music AI | ARL refresh required")
        sent = await _send_private_admin_message('', embed=embed)
        if not sent:
            logger.warning("ARL stale alert was not sent because the admin Discord user could not be resolved")
        else:
            logger.info("ARL stale alert sent privately to admin Discord user")
    except Exception as _e:
        logger.warning(f"Could not send ARL stale alert: {_e}")


def _start_arl_renewal() -> None:
    """Start the local AI's Deezer sign-in, unless one is running or it is
    not yet time to try again."""
    global _arl_auto_task
    if (_arl_auto_task and not _arl_auto_task.done()) or time.monotonic() < _arl_auto_next:
        return
    _arl_auto_task = asyncio.create_task(_renew_arl_automatically())


def _reset_arl_renewal() -> None:
    """The login is renewed: the next expiry starts afresh."""
    global _arl_auto_next, _arl_auto_unreachable_since, _arl_alert_message
    _arl_auto_next = 0.0
    _arl_auto_unreachable_since = None
    _arl_alert_message = None


async def _renew_arl_automatically() -> None:
    """One sign-in attempt. Renewed: the poll that sees the flag cleared
    resumes downloads, and nothing is sent. Failed: the admin gets the ARL
    alert once, with what went wrong, and it is tried again later. The AI
    or the gateway unreachable: tried again soon, and the admin is told only
    after ARL_AUTO_OUTAGE_ALERT_SECONDS."""
    global _arl_alert_sent, _arl_auto_next, _arl_auto_unreachable_since
    try:
        outcome, detail = await asyncio.to_thread(arl_auto.renew)
    except Exception as exc:
        outcome, detail = arl_auto.FAILED, f"{type(exc).__name__}: {exc}"
    now = time.monotonic()
    if outcome == arl_auto.RENEWED:
        _arl_auto_unreachable_since = None
        return
    if outcome == arl_auto.UNAVAILABLE:
        _arl_auto_unreachable_since = _arl_auto_unreachable_since or now
        _arl_auto_next = now + ARL_AUTO_RETRY_SECONDS
        if now - _arl_auto_unreachable_since < ARL_AUTO_OUTAGE_ALERT_SECONDS:
            return
        detail = f"the local AI couldn't be reached ({detail})"
    else:
        _arl_auto_next = now + ARL_AUTO_FAILED_RETRY_SECONDS
    logger.warning(f"Automatic Deezer sign-in did not renew the ARL: {detail}")
    if not _arl_alert_sent and os.path.exists(_ARL_STALE_FLAG):
        message = _arl_alert_message or "**Deezer ARL is stale** -- all downloads are paused."
        await send_arl_stale_alert(f"{message}\n\n**The local AI couldn't renew it:** {detail}")
        _arl_alert_sent = True


async def _refresh_cycle_status() -> None:
    """Redraw the cycle-status message when what it shows has changed.

    A user's cycle starting, finishing or being skipped may move the pair
    (guide and status) to the bottom of the channel; anything else (a new
    stage, Deezer's sign-in, an error) is edited in place, which notifies
    nobody. The first drawing after a start never moves them."""
    global _status_drawn
    _recount_library_if_due()
    async with _STATUS_LOCK:          # startup and the poll may both get here
        view = _cycle_view()
        embed = _build_cycle_status_embed(view)
        signature = _embed_signature(embed)
        if _status_drawn is not None and _status_drawn[0] == signature:
            return
        channel = await _requests_channel()
        if channel is None:
            return
        move = _status_drawn is not None and _status_drawn[1] != view['states']
        if await _ensure_cycle_status_message(channel, embed, allow_move=move):
            _status_drawn = (signature, view['states'])


def _looks_like_cycle_status_message(message) -> bool:
    """Return True when a message looks like the shared cycle-status embed."""
    try:
        if not getattr(message, 'embeds', None):
            return False
        for embed in message.embeds:
            title = getattr(embed, 'title', '') or ''
            footer_text = getattr(getattr(embed, 'footer', None), 'text', '') or ''
            if 'Download Cycle Status' in title or footer_text == _STATUS_FOOTER:
                return True
    except Exception:
        return False
    return False


def _looks_like_playlist_guide(message) -> bool:
    try:
        return any((getattr(getattr(e, 'footer', None), 'text', '') or '') == _GUIDE_FOOTER
                   for e in (getattr(message, 'embeds', None) or []))
    except Exception:
        return False


async def _find_bot_message(channel, looks_like):
    """The most recent message in the channel that `looks_like` accepts."""
    if not channel:
        return None
    try:
        async for message in channel.history(limit=50):
            if looks_like(message):
                return message
    except Exception:
        return None
    return None


async def _find_existing_cycle_status_message(channel):
    """Find the most recent shared cycle-status message already in the channel."""
    return await _find_bot_message(channel, _looks_like_cycle_status_message)


async def _prune_status_duplicates(channel, keep_ids=()) -> None:
    """Delete the status and guide messages other than the ones kept."""
    if not channel:
        return
    try:
        async for message in channel.history(limit=50):
            if getattr(message, 'id', None) in keep_ids:
                continue
            if not (_looks_like_cycle_status_message(message) or _looks_like_playlist_guide(message)):
                continue
            try:
                await message.delete()
            except Exception:
                pass
    except Exception:
        pass


# -- what the status message shows ----------------------------------------------

LIBRARY_RECOUNT_SECONDS = 3600
_library_numbers: Optional[dict] = None       # {'songs', 'probation', 'soon_to_go'}
_library_counted_at = 0.0
_library_count_task: Optional[asyncio.Task] = None


def _count_library() -> dict:
    """Songs in the library, and how many are on probation or soon to go."""
    import library_state
    songs = sum(1 for _, _, files in os.walk(library_state.LIBRARY_ROOT)
                for name in files if name.lower().endswith(library_state.AUDIO_EXTENSIONS))
    states = library_state.counts()
    return {'songs': songs, 'probation': states[library_state.PROBATION],
            'soon_to_go': states[library_state.SOON_TO_GO]}


def _recount_library_if_due() -> None:
    """Recount the library in a worker thread once an hour; the status
    message shows the newest count."""
    global _library_counted_at, _library_count_task
    if _library_count_task is not None and not _library_count_task.done():
        return
    if time.monotonic() - _library_counted_at < LIBRARY_RECOUNT_SECONDS and _library_counted_at:
        return
    _library_counted_at = time.monotonic()

    async def count():
        global _library_numbers
        try:
            numbers = await asyncio.to_thread(_count_library)
            if numbers.get('songs'):
                _library_numbers = numbers
        except Exception as exc:
            logger.debug(f"Could not count the library: {exc}")
    _library_count_task = asyncio.get_running_loop().create_task(count())

def _cycle_view() -> dict:
    """Each listener's last cycle and last nightly check, from the files the
    cycles write (cycle_status.py) and the nightly schedule (cycle_schedule.py)."""
    records: Dict[str, dict] = {}
    for raw_user, record in cycle_status.records(DATA_DIR).items():
        user = _canonical_cycle_user(raw_user) or raw_user
        held = records.get(user)
        if held is None or record['state'] == cycle_status.RUNNING or (
                held['state'] != cycle_status.RUNNING and (record['time'] or _EPOCH) > (held['time'] or _EPOCH)):
            records[user] = record
    schedule = cycle_schedule.load()
    tonight = cycle_schedule.night_in_progress(schedule)
    night = schedule.get('night') or {}
    due = set(night.get('due') or []) if tonight else set()
    done = set(night.get('done') or [])

    users = {}
    for user in sorted(set(_get_known_cycle_users()) | set(records), key=str.lower):
        if re.match(r'^user\d+$', str(user), flags=re.IGNORECASE):
            continue
        record = records.get(user)
        if record is not None and record['state'] == cycle_status.RUNNING:
            state = 'running'
        elif user in due and user not in done:
            state = 'waiting'
        elif record is None:
            state = 'none'
        elif record['state'] == cycle_status.COMPLETE and record.get('error'):
            state = 'failed'
        else:
            state = record['state']
        users[user] = {'state': state, 'record': record, 'check': cycle_schedule.user(user, schedule)}

    running = any(u['state'] == 'running' for u in users.values())
    states = (tonight, tuple(sorted(
        (user, u['state'], (u['record'] or {}).get('time').isoformat() if (u['record'] or {}).get('time') else '',
         str(u['check'].get('checked') or ''))
        for user, u in users.items())))
    return {
        'users': users, 'in_progress': tonight or running,
        'started': cycle_schedule.night_started(schedule),
        'completed': cycle_status.parse_time(night.get('finished')),
        'next_check': cycle_schedule.next_check(schedule), 'states': states,
    }


_EPOCH = datetime.min.replace(tzinfo=timezone.utc)
_USER_ORDER = ('running', 'failed', 'stopped', 'waiting', 'complete', 'skipped', 'none')
_USER_ICONS = {'running': '⏳', 'waiting': '🕒', 'complete': '✅', 'failed': '⚠️', 'stopped': '⚠️',
               'skipped': '💤', 'none': '➖'}


def _songs(n: int) -> str:
    return f"{n:,} new song" + ("" if n == 1 else "s")


def _when(moment, style: str = 'R') -> str:
    return discord.utils.format_dt(moment, style=style) if moment else "earlier"


def _sources_line(downloads: dict) -> str:
    parts = []
    for key, emoji, label in cycle_status.SOURCES:
        count = int((downloads or {}).get(key) or 0)
        if count:
            parts.append(f"{emoji} {label} **{count}**")
    return " · ".join(parts)


def _cycle_display_name(plex_user: str) -> str:
    """The listener's Discord display name, or their Plex username."""
    discord_name = next((d for d, p in DISCORD_TO_PLEX_MAPPING.items() if p == plex_user), None)
    if discord_name:
        for guild in (getattr(bot, 'guilds', None) or []):
            member = _member_by_account(guild, discord_name)
            if member is not None:
                return member.display_name
    return plex_user


def _user_field(state: str, record: Optional[dict], check: Optional[dict] = None) -> str:
    value = _last_result(state, record)
    line = _check_line(state, check)
    return f"{value}\n{line}" if line else value


def _last_result(state: str, record: Optional[dict]) -> str:
    record = record or {}
    moment = record.get('time')
    if state == 'running':
        value = f"**{record.get('phase') or 'Working'}** · {record.get('detail') or 'in progress'}\nStarted {_when(moment)}"
        so_far = int(record.get('downloaded') or 0)
        if so_far:
            value += f" · **{_songs(so_far)}** so far"
        return value
    if state == 'waiting':
        value = "Waiting for its turn tonight"
        if record.get('state') == cycle_status.COMPLETE:
            value += f"\nLast cycle: {_songs(int(record.get('total_downloaded') or 0))} {_when(moment)}"
        return value
    if state in ('complete', 'failed'):
        total = int(record.get('total_downloaded') or 0)
        if state == 'failed':
            value = f"Stopped on an error {_when(moment)}" + (f" after **{_songs(total)}**" if total else "")
        elif total:
            value = f"**{_songs(total)}** · finished {_when(moment)}"
        else:
            value = f"Nothing new this time · finished {_when(moment)}"
        sources = _sources_line(record.get('downloads') or {})
        return value + (f"\n{sources}" if sources and total else "")
    if state == 'stopped':
        return f"Stopped before it could finish · started {_when(moment)}"
    if state == 'skipped':
        return f"Skipped {_when(moment)}: {record.get('reason') or 'not enough listening'}"
    return "No cycle yet"


def _check_line(state: str, check: Optional[dict]) -> str:
    """What the last nightly check said about this listener."""
    check = check or {}
    if state in ('running', 'waiting') or not check.get('checked'):
        return ""
    reason = str(check.get('reason') or '')
    if check.get('run'):
        return f"🎶 Picked for a cycle {_when(cycle_status.parse_time(check.get('checked')))}: {reason}"
    return f"💤 Not yet: {reason}"


def _deezer_line() -> str:
    if os.path.exists(_ARL_STALE_FLAG):
        who = ("the local AI is signing in again" if arl_auto.enabled()
               else "the admin has been asked to sign in again")
        return (f"⏸️ **Deezer downloads are paused:** its sign-in expired and {who}. "
                "Requests sent meanwhile wait and download by themselves.")
    return "🟢 **Deezer** is signed in: downloads are on."


def _build_cycle_status_embed(view: Optional[dict] = None) -> discord.Embed:
    """The shared status message: every listener's cycle, the library and the next nightly check."""
    view = view or _cycle_view()
    users = view['users']
    if view['in_progress']:
        title, color = "⏳ Download cycle in progress", discord.Color.orange()
    elif any(u['record'] for u in users.values()) or view['completed']:
        title, color = "✅ Download cycles", discord.Color.green()
    else:
        title, color = "🗓️ Download cycles", discord.Color.blurple()

    embed = discord.Embed(title=title, description=_deezer_line(), color=color)

    ordered = sorted(users.items(), key=lambda item: (_USER_ORDER.index(item[1]['state']), item[0].lower()))
    for user, info in ordered[:20]:
        embed.add_field(name=f"{_USER_ICONS[info['state']]} {_cycle_display_name(user)}"[:256],
                        value=_user_field(info['state'], info['record'], info['check'])[:1024], inline=False)

    newest = max((u['record'] for u in users.values() if (u['record'] or {}).get('library')),
                 key=lambda r: r.get('time') or _EPOCH, default=None)
    stats = _library_numbers or (newest or {}).get('library')
    if stats:
        embed.add_field(name="📚 Library", value=(
            f"**{int(stats.get('songs') or 0):,}** songs\n"
            f"🌱 **{int(stats.get('probation') or 0):,}** on probation\n"
            f"🍂 **{int(stats.get('soon_to_go') or 0):,}** soon to go"), inline=True)

    if view['in_progress']:
        due = [u for u in users.values() if u['state'] in ('running', 'waiting')]
        embed.add_field(name="🌙 Tonight", value=(
            f"Started {_when(view['started'])}\n**{len(due)}** listener" + ("" if len(due) == 1 else "s")
            + " still to go"), inline=True)
    elif view['next_check']:
        value = f"{_when(view['next_check'])}\n{_when(view['next_check'], 't')}, at the quietest hour"
        value += "\nA cycle only for those who listened a lot lately"
        embed.add_field(name="🗓️ Next check", value=value, inline=True)

    if _PENDING_ERROR_MESSAGES:
        lines = [f"• {error.strip().replace(chr(10), ' ')[:180]}" for error, _until in _PENDING_ERROR_MESSAGES[-5:]]
        embed.add_field(name="⚠️ Recent errors", value="\n".join(lines)[:1024], inline=False)

    embed.set_footer(text=_STATUS_FOOTER)
    return embed


def _build_playlist_guide_embed() -> discord.Embed:
    """The pinned how-to, in short, shown above the status message."""
    lines = [
        "🔗 **A song or a playlist:** paste its link here (Spotify, YouTube, TikTok, Instagram or Shazam).",
        "🤖 **A playlist from a description:** type `/ai_playlist`. Here it's for everyone; "
        "in your own thread it's just for you.",
        "📌 **A whole album, or everything by an artist:** pin it in Plexamp (⋯ → **Pin to Home**). "
        "A pinned playlist gets one new song a night. Type `/pins` once to switch this on.",
        "🛠️ **Wrong title, artist or cover?** Add the song to your **Fix Metadata** playlist.",
    ]
    note = os.environ.get('DISCORD_GUIDE_NOTE', '').strip()
    if note:
        lines.append(f"\n{note}")
    embed = discord.Embed(title="🎶 Getting music", description="\n".join(lines), color=discord.Color.blurple())
    embed.set_footer(text=_GUIDE_FOOTER)
    return embed


# -- keeping the two messages at the bottom of the channel ------------------------

async def _pin_message(message) -> None:
    """Pin a bot message so it's easy to find regardless of channel scroll
    position. Best-effort: pin limits/permission issues are logged and
    otherwise ignored.

    Every pin makes Discord post its own "X pinned a message to this channel"
    system notice; the one this pin triggered is removed so they don't pile up.
    """
    try:
        if not getattr(message, 'pinned', False):
            await message.pin(reason="Keep the download-cycle status and playlist guide visible")
            try:
                channel = message.channel
                async for recent in channel.history(limit=5):
                    if (
                        getattr(recent, 'type', None) == discord.MessageType.pins_add
                        and bot.user is not None
                        and getattr(recent.author, 'id', None) == bot.user.id
                    ):
                        await recent.delete()
                        break
            except Exception as _notice_err:
                logger.debug(f"Could not clean up pin system notice: {_notice_err}")
    except Exception as _e:
        logger.debug(f"Could not pin message: {_e}")


def _embed_signature(embed) -> tuple:
    colour = getattr(embed, 'colour', None) or getattr(embed, 'color', None)
    footer = getattr(embed, 'footer', None)
    fields = tuple((getattr(f, 'name', '') or '', getattr(f, 'value', '') or '', bool(getattr(f, 'inline', False)))
                   for f in (getattr(embed, 'fields', None) or []))
    return (
        getattr(embed, 'title', None) or '',
        getattr(embed, 'description', None) or '',
        getattr(colour, 'value', colour),
        getattr(footer, 'text', None) or '',
        fields,
    )


def _cycle_status_embed_changed(message, embed: discord.Embed) -> bool:
    """True when `embed` would actually alter the message already posted."""
    existing = (getattr(message, 'embeds', None) or [None])[0]
    if existing is None:
        return True
    try:
        return _embed_signature(existing) != _embed_signature(embed)
    except Exception:
        return True


async def _newest_message_ids(channel, count: int) -> list:
    """Ids of the newest messages that exist, newest first.

    `channel.last_message_id` is not usable for this: Discord keeps pointing it
    at deleted messages (such as the "pinned a message" notice removed right
    after each pin)."""
    ids = []
    try:
        async for message in channel.history(limit=count):
            ids.append(getattr(message, 'id', None))
    except Exception:
        pass
    return ids


async def _ensure_cycle_status_message(channel, embed: discord.Embed, allow_move: bool = True) -> bool:
    """Create or update the pinned pair: the playlist guide, and the
    cycle-status message under it. Returns whether the status is shown.

    They are edited in place when they are still the last two messages, when
    nothing changed, or when allow_move is False (updates that are not a cycle
    starting or ending: an edit notifies nobody, while posting again would
    look to the channel like a new download cycle). Otherwise, or when one of
    them is missing, both are posted again at the bottom of the channel.
    """
    global _CYCLE_STATUS_MESSAGE, _PLAYLIST_GUIDE_MESSAGE

    status = _CYCLE_STATUS_MESSAGE or await _find_existing_cycle_status_message(channel)
    guide = _PLAYLIST_GUIDE_MESSAGE or await _find_bot_message(channel, _looks_like_playlist_guide)
    guide_embed = _build_playlist_guide_embed()

    if status is not None and guide is not None:
        status_changed = _cycle_status_embed_changed(status, embed)
        guide_changed = _cycle_status_embed_changed(guide, guide_embed)
        at_bottom = (await _newest_message_ids(channel, 2)) == [status.id, guide.id]
        if at_bottom or not allow_move or not (status_changed or guide_changed):
            try:
                if guide_changed:
                    guide = await guide.edit(embed=guide_embed) or guide
                if status_changed:
                    # edit() returns the updated message; the old object keeps the old embed.
                    status = await status.edit(embed=embed) or status
                await _pin_message(guide)
                await _pin_message(status)
                _CYCLE_STATUS_MESSAGE, _PLAYLIST_GUIDE_MESSAGE = status, guide
                if status_changed or guide_changed:
                    await _prune_status_duplicates(channel, keep_ids=(status.id, guide.id))
                return True
            except Exception as _e:
                logger.debug(f"Could not update the status messages in place: {_e}")

    # Post the pair again at the bottom: the guide first, the status under it.
    # The old ones are unpinned first so Discord doesn't keep stale pins.
    for old in (status, guide):
        if old is None:
            continue
        try:
            if getattr(old, 'pinned', False):
                await old.unpin(reason="Posting the updated message at the bottom")
        except Exception:
            pass
        try:
            await old.delete()
        except Exception:
            pass
    _CYCLE_STATUS_MESSAGE = _PLAYLIST_GUIDE_MESSAGE = None
    await _prune_status_duplicates(channel)
    try:
        guide = await channel.send(embed=guide_embed)
        _PLAYLIST_GUIDE_MESSAGE = guide
        await _pin_message(guide)
        status = await channel.send(embed=embed)
        _CYCLE_STATUS_MESSAGE = status
        await _pin_message(status)
        return True
    except Exception as _e:
        logger.warning(f"Could not send the cycle status message: {_e}")
        return False


@tasks.loop(seconds=5)
async def check_arl_and_notifications() -> None:
    """Periodic task: check for ARL stale alert + drain general error notification queue.

    Runs every 60 seconds.  Two things happen:
      1. If DATA_DIR/arl_alert.json exists (written by app.py / downloader.py),
         send the admin alert embed and delete the file.
      2. If DATA_DIR/arl_stale.flag was cleared (ARL refreshed), send a
         "downloads resumed" confirmation message.
      3. Drain up to 10 entries from discord_notifications.jsonl (error queue
         written by notify_discord_error in app.py) and post them.
    """
    global _arl_alert_sent, _arl_status_shown, _arl_alert_message, CYCLE_RUNNING, CYCLE_USER

    # -- 0. Download cycles (cycle_status.py) ------------------------------------
    # Each user's cycle writes its own files; a running one blocks requests.
    _was_running = CYCLE_RUNNING
    _running = cycle_status.running_users(DATA_DIR)
    CYCLE_RUNNING = bool(_running)
    CYCLE_USER    = ', '.join(_canonical_cycle_user(u) or u for u in _running)
    if _was_running and not CYCLE_RUNNING:
        # Every cycle is done: the "request held during a cycle" replies go.
        async with PENDING_REJECTION_LOCK:
            for _rm in list(PENDING_REJECTION_MESSAGES):
                try:
                    await _rm.delete()
                except Exception:
                    pass
            PENDING_REJECTION_MESSAGES.clear()

    # -- 2. ARL stale alert -------------------------------------------------------
    if os.path.exists(_ARL_ALERT_FILE):
        try:
            with open(_ARL_ALERT_FILE, 'r') as _f:
                payload = json.load(_f)
            os.remove(_ARL_ALERT_FILE)  # delete BEFORE sending so we never double-send
            msg = payload.get('message', 'Deezer ARL is stale -- please log in to Deezer.')
            if not _arl_alert_sent:
                if arl_auto.enabled():
                    _arl_alert_message = msg   # sent only if the local AI can't renew it
                else:
                    await send_arl_stale_alert(msg)
                    _arl_alert_sent = True
        except Exception as _e:
            logger.debug(f"ARL alert file read error: {_e}")

    _arl_stale_now = os.path.exists(_ARL_STALE_FLAG)
    if _arl_stale_now and arl_auto.enabled():
        _start_arl_renewal()
    if _arl_stale_now and _arl_status_shown is not True:
        _arl_status_shown = True
        await _refresh_cycle_status()

    # -- 3. ARL refreshed confirmation -------------------------------------------
    if not _arl_stale_now and _arl_status_shown is not False:
        # The flag was cleared (or the bot started after a refresh): the status
        # message drops its "paused" line and the admin hears it is fixed.
        _had_arl_alert = _arl_alert_sent
        _arl_alert_sent = False
        _reset_arl_renewal()
        try:
            await _refresh_cycle_status()
            _arl_status_shown = False
            # Requests sent while the login was expired download now.
            asyncio.create_task(_resume_held_requests())
            # Send admin confirmation
            if _had_arl_alert:
                sent = await _send_private_admin_message(
                    "**Deezer ARL refreshed** — downloads have resumed automatically."
                )
                if not sent:
                    logger.debug("ARL resume notification skipped: admin Discord user could not be resolved")
                else:
                    logger.info("ARL refreshed notification sent to admin")
        except Exception as _e:
            logger.debug(f"ARL resume notification error: {_e}")
    elif _arl_stale_now and not _arl_alert_sent:
        logger.debug(f"ARL stale flag exists but alert not yet sent (_arl_alert_sent={_arl_alert_sent})")
    try:
        await _deliver_admin_notices()
    except Exception as _e:
        logger.debug(f"Admin notice delivery error: {_e}")
    try:
        await _deliver_request_choices()
    except Exception as _e:
        logger.debug(f"Request question delivery error: {_e}")

    # -- 4. Errors queued by notify_discord_error, then the status message ------
    await _show_error_notices()
    try:
        await _refresh_cycle_status()
    except Exception as _e:
        logger.debug(f"Could not refresh the cycle status message: {_e}")


async def _show_error_notices() -> bool:
    """Error notices (notify_discord_error) in the cycle status message, each
    for its delete_after. Returns whether they changed; the message itself is
    redrawn only when what it shows changes (_refresh_cycle_status): editing
    it on every poll gets the bot rate limited by Discord."""
    errors_changed = _drop_expired_errors()
    if os.path.exists(_NOTIF_FILE):
        lines_to_keep = []
        sent = 0
        try:
            with open(_NOTIF_FILE, 'r') as _f:
                raw_lines = _f.readlines()
            for line in raw_lines:
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                except Exception:
                    lines_to_keep.append(line)
                    continue

                ntype = entry.get('type', 'error')
                if ntype in ('cycle_start', 'cycle_complete'):
                    # check_arl_and_notifications reads cycles from their own
                    # files; posting these too would double-post.
                    continue

                if sent < 10:
                    msg = entry.get('message', 'Unknown error')
                    try:
                        shown_for = float(entry.get('delete_after', 300) or 0)
                    except (TypeError, ValueError):
                        shown_for = 300.0
                    _PENDING_ERROR_MESSAGES.append((msg, time.time() + shown_for if shown_for > 0 else None))
                    sent += 1
                else:
                    lines_to_keep.append(line)

            # Rewrite file with unsent lines
            if raw_lines:
                with open(_NOTIF_FILE, 'w') as _f:
                    _f.write('\n'.join(lines_to_keep) + ('\n' if lines_to_keep else ''))
            errors_changed = errors_changed or sent > 0
        except Exception as _e:
            logger.debug(f"Notification drain error: {_e}")
    return errors_changed
    return errors_changed


@check_arl_and_notifications.before_loop
async def before_arl_check():
    """Wait until the bot is fully ready before starting the poll task."""
    await bot.wait_until_ready()


@bot.event
async def on_member_join(member: discord.Member):
    """A new member joined: reload the Wizarr mapping so their Discord handle
    maps to their Plex user. MusicAI sends no onboarding messages."""
    if not member or member.bot:
        return
    try:
        reloaded = reload_wizarr_mapping()
        if reloaded:
            logger.info(f"Reloaded Wizarr mapping after member join: {member.display_name} ({member.id})")
        else:
            logger.debug("No Wizarr mapping found to reload on member join")
    except Exception as exc:
        logger.debug(f"Error reloading Wizarr mapping on member join: {exc}")


class _NoMessage:
    """Stands in for a DM that couldn't be delivered, so the request's
    status updates and clean-up become no-ops instead of errors."""
    id = None

    async def edit(self, *args, **kwargs):
        return self

    async def delete(self, *args, **kwargs):
        return None

    async def add_reaction(self, *args, **kwargs):
        return None


REQUEST_THREADS_FILE = os.path.join(DATA_DIR, 'request_threads.json')
_REQUEST_THREAD_LOCK = asyncio.Lock()


def _load_request_threads() -> Dict[str, int]:
    try:
        with open(REQUEST_THREADS_FILE) as fh:
            return {str(k): int(v) for k, v in (json.load(fh) or {}).items()}
    except Exception:
        return {}


def _save_request_threads(threads: Dict[str, int]) -> None:
    tmp = REQUEST_THREADS_FILE + '.tmp'
    with open(tmp, 'w') as fh:
        json.dump(threads, fh, indent=1)
    os.replace(tmp, REQUEST_THREADS_FILE)


async def _request_thread(channel, user) -> Optional[discord.Thread]:
    """The user's private requests thread under the requests channel —
    created on their first request, then reused. Only the user and the admin
    are in it (plus anyone with Manage Threads), and everything about their
    downloads stays there. An archived thread reopens when the bot posts in it."""
    async with _REQUEST_THREAD_LOCK:
        threads = _load_request_threads()
        thread = None
        thread_id = threads.get(str(user.id))
        if thread_id:
            thread = bot.get_channel(thread_id)
            if thread is None:
                try:
                    thread = await bot.fetch_channel(thread_id)
                except (discord.NotFound, discord.Forbidden):
                    thread = None
                except Exception as exc:
                    logger.debug(f"Could not fetch request thread {thread_id}: {exc}")
                    thread = None
            if thread is not None and getattr(thread, 'locked', False):
                thread = None
        if thread is not None:
            return thread
        if channel is None:
            return None
        try:
            thread = await channel.create_thread(
                name=f"🎵 {user.display_name}'s requests", type=discord.ChannelType.private_thread,
                invitable=False, auto_archive_duration=_THREAD_SHOWN_MINUTES)
            await thread.add_user(user)
            admin = _admin_member(channel.guild)
            if admin is not None and admin.id != user.id:
                await thread.add_user(admin)
            await thread.send(
                f"🔒 {user.mention}, this is your private requests thread: only you and the admin can see it. "
                f"Paste links here, in {channel.mention}, or use `/request` — everything about your downloads stays here.")
        except Exception as exc:
            logger.warning(f"Could not open a private requests thread for {user}: {exc}")
            return None
        threads[str(user.id)] = thread.id
        _save_request_threads(threads)
        logger.info(f"Opened private requests thread for {user} ({thread.id})")
        return thread


class _ThreadReply:
    """Everything the bot says about a song request goes into the requester's
    private thread and stays there (nothing is auto-deleted)."""

    def __init__(self, thread):
        self.thread = thread

    async def send(self, content=None, **kwargs):
        kwargs.pop("delete_after", None)
        try:
            return await self.thread.send(content, **kwargs)
        except Exception as exc:
            logger.debug(f"Request reply failed: {exc}")
            return _NoMessage()

    reply = send


_ARL_HELD_FILE = os.path.join(DATA_DIR, 'arl_held_requests.json')


def _hold_request(message, thread) -> None:
    """Keep a request made while Deezer's login is expired, to handle it once
    the login is renewed."""
    entry = {'author_id': getattr(message.author, 'id', None), 'thread_id': getattr(thread, 'id', None),
             'guild_id': getattr(getattr(message, 'guild', None), 'id', None), 'content': message.content or '',
             'message_id': getattr(message, 'id', None), 'at': datetime.now().isoformat(timespec='seconds')}
    try:
        with request_history.editing(_ARL_HELD_FILE) as held:
            held.setdefault('requests', []).append(entry)
        logger.info(f"⏸️ Request held until Deezer's login is renewed: {entry['content'][:80]!r}")
    except (OSError, ValueError) as exc:
        logger.error(f"Could not keep the request for later: {exc}")


async def _resume_held_requests() -> int:
    """Handle the requests kept while Deezer's login was expired, each in its
    requester's thread, as if just sent. Returns how many were taken up."""
    try:
        with request_history.editing(_ARL_HELD_FILE) as held:
            waiting, held['requests'] = list(held.get('requests') or []), []
    except (OSError, ValueError) as exc:
        logger.error(f"Could not read the requests kept while Deezer's login was expired: {exc}")
        return 0
    done = 0
    for entry in waiting:
        try:
            guild = bot.get_guild(entry['guild_id']) or await bot.fetch_guild(entry['guild_id'])
            member = guild.get_member(entry['author_id']) or await guild.fetch_member(entry['author_id'])
            thread = bot.get_channel(entry['thread_id']) or await bot.fetch_channel(entry['thread_id'])
            reply = _ThreadReply(thread)
            await reply.send(f"▶️ Deezer's login is back: downloading the request you sent at "
                             f"{entry['at'][11:16]} now.", suppress_embeds=True)
            await _handle_request(_RequestShim(member, thread, guild, entry['content'], entry.get('message_id')),
                                  reply, requested=True)
            done += 1
        except Exception as exc:
            logger.warning(f"Could not take up a request kept while Deezer's login was expired: {exc}")
    if done:
        logger.info(f"▶️ Took up {done} request(s) kept while Deezer's login was expired")
    return done


class _RequestShim:
    """What the request handler reads from a request: the requester, where
    replies go and the text with the links. Deleting it does nothing — a
    link posted in a private thread stays as the request's record."""

    def __init__(self, author, channel, guild, content: str, message_id=None):
        self.author = author
        self.channel = channel
        self.guild = guild
        self.content = content or ""
        self.attachments = []
        self.id = message_id

    async def delete(self, *args, **kwargs):
        return None


async def _handle_request(message, private, requested: bool = False):
    """Handle a music request (links), made with /request or the
    private-request button. Every answer goes through `private` — ephemeral
    replies only the requester sees in the channel."""

    # Guard: queue requests during an active download cycle instead of blocking.
    # Check both the in-memory flag AND the file directly — no polling lag.
    if CYCLE_RUNNING or _any_cycle_running_file():
        # Determine if message is in any request channel
        _in_music_ch = requested
        if requested:
            pass
        elif DISCORD_MAIN_CHANNEL and hasattr(message.channel, 'id'):
            _in_music_ch = (message.channel.id == DISCORD_MAIN_CHANNEL)
        elif DISCORD_MAIN_CHANNEL_NAME and hasattr(message.channel, 'name'):
            _in_music_ch = (message.channel.name.lower() == DISCORD_MAIN_CHANNEL_NAME.lower())

        if _in_music_ch and message.author != bot.user:
            logger.info(f"⏳ Queuing request from {message.author} — download cycle in progress")
            # Don't delete the message - let it be processed but inform user it's queued
            embed = discord.Embed(
                title="⏳ Request Queued — Download Cycle Running",
                description=(
                    f"**{message.author.display_name}**, your request has been queued.\n\n"
                    f"A download cycle is currently running for **{CYCLE_USER or 'the system'}** "
                    "and your request will be processed once the cycle completes."
                ),
                color=discord.Color.orange(),
            )
            embed.set_footer(text="Music AI | Request queued for processing")
            try:
                sent = await private.reply(embed=embed)
                async with PENDING_REJECTION_LOCK:
                    PENDING_REJECTION_MESSAGES.append(sent)
            except Exception:
                pass
            # Continue processing the message normally - it will be queued

    # Guard: while Deezer's login (ARL) is expired, downloads are paused: the
    # request is kept and handled by itself once the admin renews the login
    # (_resume_held_requests), so nobody has to send it again.
    if os.path.exists(_ARL_STALE_FLAG):
        thread = getattr(private, 'thread', None) or message.channel
        _hold_request(message, thread)
        await private.reply(
            "⏸️ Deezer's login has expired, so downloads are paused. Your request is saved: it downloads "
            "by itself as soon as the admin renews the login. No need to send it again."
        )
        return

    # Global guard: if a cleanup is running, queue requests instead of blocking.
    # This removes the user's original message and posts a replacement queued message
    # which is tracked so it can be deleted when the cleanup finishes.
    try:
        if CLEANUP_RUNNING:
            # Determine if the message looks like a request
            is_in_music_requests = requested
            if requested:
                pass
            elif DISCORD_MAIN_CHANNEL:
                is_in_music_requests = (message.channel.id == DISCORD_MAIN_CHANNEL)
            elif DISCORD_MAIN_CHANNEL_NAME:
                try:
                    is_in_music_requests = (message.channel.name.lower() == DISCORD_MAIN_CHANNEL_NAME.lower())
                except Exception:
                    is_in_music_requests = False

            # Check for URLs in the message (best-effort)
            urls = []
            try:
                if extract_urls_from_text:
                    urls = extract_urls_from_text(message.content or '')
                else:
                    urls = re.findall(r'https?://[^\s]+', message.content or '') if message.content else []
            except Exception:
                urls = []

            looks_like_request = bool(
                is_in_music_requests or
                message.attachments or
                urls or
                (message.content and message.content.strip().startswith('!'))
            )

            if looks_like_request:
                # Don't delete the message - let it be processed but inform user it's queued
                embed = discord.Embed(
                    title="⏳ Request Queued — Cleanup In Progress",
                    description=(f"A library cleanup is currently running for **{CLEANUP_OWNER or 'another user'}**."
                                 " Your request has been queued and will be processed once cleanup completes."),
                    color=discord.Color.orange()
                )
                try:
                    sent = await private.reply(embed=embed)
                    async with PENDING_REJECTION_LOCK:
                        PENDING_REJECTION_MESSAGES.append(sent)
                except Exception:
                    pass
                # Continue processing the message normally - it will be queued
    except Exception:
        logger.debug("Error during global cleanup queue guard")
    
    # ═══════════════════════════════════════════════════════════════════════════════
    # SECTION 2: HANDLE MUSIC REQUESTS CHANNEL
    # ═══════════════════════════════════════════════════════════════════════════════
    
    is_in_music_requests = requested
    if requested:
        pass
    elif DISCORD_MAIN_CHANNEL:
        is_in_music_requests = message.channel.id == DISCORD_MAIN_CHANNEL
    elif DISCORD_MAIN_CHANNEL_NAME:
        is_in_music_requests = message.channel.name.lower() == DISCORD_MAIN_CHANNEL_NAME.lower()
    
    if is_in_music_requests:
        logger.debug(f"📨 Message received in music_requests channel: {message.content[:50]}")
        if not (extract_link_metadata and extract_urls_from_text):
            logger.error("extract_link_metadata or extract_urls_from_text is not available. Link extraction is disabled.")
            await private.reply("❌ Link extraction is currently unavailable. Please contact the admin.")
            return
        # If a cleanup is running, reject new incoming requests in the music channel.
        try:
            if CLEANUP_RUNNING:
                try:
                    await message.delete()
                except Exception:
                    pass
                embed = discord.Embed(
                    title="⏳ Cleanup In Progress",
                    description=(f"A library cleanup is currently running for **{CLEANUP_OWNER}**."
                                 " New requests are temporarily blocked."),
                    color=discord.Color.red()
                )
                try:
                    sent = await private.send(embed=embed)
                    async with PENDING_REJECTION_LOCK:
                        PENDING_REJECTION_MESSAGES.append(sent)
                except Exception:
                    pass
                return
        except Exception:
            logger.debug("Error handling cleanup guard in music_requests channel")

        # Extract URLs from the message
        try:
            urls = extract_urls_from_text(message.content or '')
        except Exception as e:
            logger.error(f"❌ Error extracting URLs from message: {e}")
            await private.reply("❌ Could not extract URLs from your message.")
            return

        if urls and not requested:
            # The link is the request; it doesn't stay in the channel.
            try:
                await message.delete()
            except Exception as exc:
                logger.debug(f"Could not take the request down from the channel: {exc}")
        if not urls:
            logger.info(f"No URLs found in message from {message.author}")
            await private.reply("❌ No valid links found in your message.")
            return

        # Re-extract URLs from message (for download queueing)
        urls = extract_urls_from_text(message.content)
        
        if urls:
            logger.info(f"🎵 Music request from {message.author} in #{getattr(message.channel, 'name', '?')}: {len(urls)} link(s)")
            
            for url in urls:
                try:
                    # Determine if it's a valid music link (YouTube, TikTok, Shazam, or Spotify)
                    if link_site(url) not in ('youtube', 'tiktok', 'shazam', 'spotify'):
                        logger.debug(f"Skipping non-music URL: {url}")
                        continue
                    
                    # Extract metadata from link
                    metadata = None
                    try:
                        metadata = await extract_link_metadata(url, message.content or '')
                    except asyncio.TimeoutError:
                        logger.warning(f"⚠️ Link extraction timeout: {url}")
                        await private.reply(f"⏱️ **Extraction Timeout**: Link took too long to process: {url}\n\nThis usually means:\n• The video/page is not loading properly\n• The service is experiencing issues")
                        continue
                    except Exception as extract_err:
                        logger.warning(f"⚠️ Link extraction error: {extract_err}")
                        await private.reply(f"⚠️ Could not extract song information from: {url}\n\nError: {str(extract_err)[:100]}")
                        continue
                    
                    if not metadata:
                        logger.warning(f"⚠️ Could not extract metadata from link: {url}")
                        # Provide more helpful error message
                        error_msg = f"⚠️ Could not extract song information from: {url}\n\n**Troubleshooting:**\n"
                        if 'list=' in url.lower():
                            error_msg += "• YouTube: Make sure the playlist is public or unlisted and its videos still play\n"
                        elif link_site(url) == 'youtube':
                            error_msg += "• YouTube: Make sure it's a music video (not a livestream or private video)\n• Try a direct video link instead of a shortened URL\n"
                        elif link_site(url) == 'tiktok':
                            error_msg += "• TikTok: Make sure the video is public and not deleted\n"
                        elif link_site(url) == 'spotify':
                            error_msg += "• Spotify: Make sure it's a direct track, album, or playlist link (not an artist profile)\n"
                        error_msg += "• If the problem persists, contact the admin"
                        await private.reply(error_msg)
                        continue
                    
                    # Check if it's a playlist
                    if metadata.get('type') == 'playlist':
                        logger.info(f"📋 Detected playlist: {metadata.get('name')} with {len(metadata.get('tracks', []))} tracks")
                        
                        # Get user info
                        discord_user = message.author.name
                        plex_user = DISCORD_TO_PLEX_MAPPING.get(discord_user.lower())
                        
                        if not plex_user:
                            logger.warning(f"⚠️ Discord user '{discord_user}' not found in DISCORD_TO_PLEX_MAPPING")
                            await private.reply(f"⚠️ Your Discord user '{discord_user}' is not set up in the music system. Contact admin to add you.")
                            continue
                        
                        # Verify user's library exists
                        user_library = get_user_library(plex_user)
                        if not user_library or not os.path.exists(user_library):
                            logger.error(f"❌ Library not found for user '{plex_user}' at {user_library}")
                            await private.reply(f"❌ Library not found for user '{plex_user}'. Contact admin.")
                            continue
                        
                        # Send initial message
                        playlist_name = metadata.get('name', 'Unknown Playlist')
                        tracks = metadata.get('tracks', [])
                        total_tracks = len(tracks)
                        source = metadata.get('source') or 'link'
                        unavailable = metadata.get('unavailable') or 0
                        left_out = f" ({unavailable} private or deleted on YouTube, left out)" if unavailable else ""
                        
                        initial_embed = discord.Embed(
                            title="📋 Playlist Download Started",
                            description=f"**{playlist_name}**\n{total_tracks} tracks{left_out}",
                            color=discord.Color.blue()
                        )
                        initial_embed.add_field(name="👤 User", value=plex_user, inline=False)
                        initial_embed.add_field(name="⏳ Status", value="Starting downloads...", inline=False)
                        
                        status_message = await private.reply(embed=initial_embed)

                        # A playlist that is an album Deezer has: each song is that
                        # album's track, by its real artist (album_match).
                        deezer_album = await asyncio.to_thread(album_match.find_album, playlist_name, tracks)
                        if deezer_album:
                            label_album_tracks(tracks, deezer_album)
                            lidarr_album_started, lidarr_album_match = False, None
                        else:
                            lidarr_album_started, lidarr_album_match = await try_lidarr_playlist_download(
                                playlist_name, tracks
                            )
                        if lidarr_album_started:
                            initial_embed.set_field_at(
                                1,
                                name="⏳ Status",
                                value=(
                                    f"Lidarr is searching the full album: "
                                    f"{lidarr_album_match['artist']} - {lidarr_album_match['album']}"
                                ),
                                inline=False,
                            )
                            await status_message.edit(embed=initial_embed)
                            logger.info(
                                f"📋 Playlist '{playlist_name}' handled as a whole album by Lidarr; "
                                "skipping per-track fallback downloads"
                            )

                        # Download each track only when the playlist was not accepted as an album.
                        downloaded_tracks = []
                        failed_tracks = []
                        
                        tracks_to_download = [] if lidarr_album_started else tracks
                        for idx, track in enumerate(tracks_to_download, 1):
                            try:
                                artist = track['artist']
                                title = track['title']
                                album = track.get('album', '')
                                
                                logger.info(f"📥 [{idx}/{total_tracks}] Downloading: {artist} - {title}")
                                
                                # Try immediate download — pass the track's own URL if available,
                                # not the outer playlist URL
                                track_url = track.get('url') or track.get('uri') or None
                                download_success, download_mode, download_result = await try_immediate_download(
                                    plex_user, artist, title, album, track_url, f"{source}_playlist",
                                    request_context=playlist_track_context(source, track),
                                    discord_user=discord_user,
                                )
                                
                                if download_success or download_mode == "existing":
                                    # Use the artist/title that download_track actually resolved —
                                    # it may have corrected a swap (e.g. "Shiks Me To Zeba" / "Uzexihxukqu"
                                    # → "Uzexihxukqu" / "Shiks Me To Zeba") or stripped a fan-channel prefix.
                                    _meta = download_result.get('metadata', {}) if isinstance(download_result, dict) else {}
                                    _resolved_artist = _meta.get('artist') or artist
                                    _resolved_title  = _meta.get('title')  or title
                                    downloaded_tracks.append({
                                        'str': f"{_resolved_artist} - {_resolved_title}",
                                        'artist': _resolved_artist,
                                        'title': _resolved_title,
                                        'album': _meta.get('album') or album,
                                        'file': download_result.get('file_path') if isinstance(download_result, dict) else None,
                                    })
                                    logger.info(f"✅ [{idx}/{total_tracks}] Success: {_resolved_artist} - {_resolved_title}")
                                else:
                                    failed_tracks.append(f"{artist} - {title}")
                                    logger.warning(f"❌ [{idx}/{total_tracks}] Failed: {artist} - {title}")
                                
                                # Update status every 5 tracks or at the end
                                if idx % 5 == 0 or idx == total_tracks:
                                    try:
                                        progress_embed = discord.Embed(
                                            title="📋 Playlist Download In Progress",
                                            description=f"**{playlist_name}**",
                                            color=discord.Color.blue()
                                        )
                                        progress_embed.add_field(
                                            name="📊 Progress",
                                            value=f"{idx}/{total_tracks} processed",
                                            inline=False
                                        )
                                        progress_embed.add_field(
                                            name="✅ Downloaded",
                                            value=str(len(downloaded_tracks)),
                                            inline=True
                                        )
                                        progress_embed.add_field(
                                            name="❌ Failed",
                                            value=str(len(failed_tracks)),
                                            inline=True
                                        )
                                        await status_message.edit(embed=progress_embed)
                                    except Exception as e:
                                        logger.debug(f"Could not update status message: {e}")
                            
                            except Exception as track_err:
                                logger.error(f"❌ Error downloading track {idx}: {track_err}")
                                failed_tracks.append(f"{track.get('artist', 'Unknown')} - {track.get('title', 'Unknown')}")
                        
                        # Trigger final Plex refresh
                        try:
                            logger.info(f"🔄 Triggering final Plex refresh for playlist")
                            await refresh_plex_library(plex_user)
                        except Exception as e:
                            logger.error(f"Could not refresh Plex: {e}")
                        
                        # Send final summary
                        summary_embed = discord.Embed(
                            title=("📀 Album Download Started" if lidarr_album_started else "📋 Playlist Download Complete"),
                            description=f"**{playlist_name}**",
                            color=discord.Color.green() if not failed_tracks else discord.Color.orange()
                        )
                        summary_embed.add_field(
                            name="📊 Summary",
                            value=(
                                f"Lidarr search started for {total_tracks} tracks"
                                if lidarr_album_started else f"Total: {total_tracks} tracks"
                            ),
                            inline=False
                        )
                        summary_embed.add_field(
                            name="✅ Successfully Downloaded",
                            value=str(len(downloaded_tracks)),
                            inline=True
                        )
                        summary_embed.add_field(
                            name="❌ Failed",
                            value=str(len(failed_tracks)),
                            inline=True
                        )
                        
                        # Add list of downloaded tracks (up to 10)
                        if downloaded_tracks:
                            track_list = "\n".join(t['str'] for t in downloaded_tracks[:10])
                            if len(downloaded_tracks) > 10:
                                track_list += f"\n... and {len(downloaded_tracks) - 10} more"
                            summary_embed.add_field(
                                name="🎵 Downloaded Tracks",
                                value=track_list,
                                inline=False
                            )
                        
                        # Add list of failed tracks (up to 5)
                        if failed_tracks:
                            failed_list = "\n".join(failed_tracks[:5])
                            if len(failed_tracks) > 5:
                                failed_list += f"\n... and {len(failed_tracks) - 5} more"
                            summary_embed.add_field(
                                name="❌ Failed Tracks",
                                value=failed_list,
                                inline=False
                            )
                        
                        try:
                            # Delete the status/progress message
                            await status_message.delete()
                            logger.info(f"🗑️ Deleted playlist progress message")
                        except Exception as e:
                            logger.debug(f"Could not delete status message: {e}")
                        
                        # Delete original message
                        try:
                            await message.delete()
                            logger.info(f"🗑️ Deleted playlist request message from {message.author}")
                        except Exception as e:
                            logger.debug(f"Could not delete original message: {e}")
                        
                        # Send final summary as a NEW message (not an edit)
                        try:
                            await private.send(embed=summary_embed, delete_after=300)
                            logger.info(f"✅ Sent final playlist summary")
                        except Exception as e:
                            logger.error(f"Could not send final summary: {e}")
                        
                        # If the "playlist" is really just an album (a Spotify/YouTube
                        # playlist someone made that's just an artist's album track-for-
                        # track, named after that album), skip creating a Plex playlist —
                        # the tracks already get grouped as that album in the library, so
                        # a same-named playlist would just be redundant clutter.
                        #
                        # A direct Spotify /album/ link (metadata['is_album']) is trusted
                        # outright — it's a real album by definition, not a heuristic guess.
                        # Everything else (YouTube playlists, user-made Spotify playlists)
                        # still goes through the fuzzy name/consistency check, since the
                        # display name here is "Artist - Album" for messaging purposes and
                        # won't itself pass that heuristic's name-similarity threshold.
                        skip_playlist_as_album = bool(metadata.get('is_album')) or playlist_matches_own_album(
                            playlist_name, downloaded_tracks
                        ) or bool(deezer_album and deezer_album['coverage'] >= 0.8)
                        if skip_playlist_as_album:
                            logger.info(
                                f"📀 '{playlist_name}' matches its own album name — skipping redundant "
                                f"Plex playlist creation (tracks are already grouped as that album)"
                            )

                        record_playlist_request(plex_user, playlist_name, url, tracks, downloaded_tracks,
                                                discord_user=discord_user)

                        # Create Plex playlist with downloaded tracks
                        if downloaded_tracks and PLEX_AVAILABLE and not skip_playlist_as_album:
                            try:
                                logger.info(f"📋 Creating Plex playlist '{playlist_name}' for user {plex_user}")

                                plex_url_pl = os.environ.get('PLEX_URL', '').strip()
                                if not plex_url_pl:
                                    logger.warning("PLEX_URL unavailable — skipping playlist creation")
                                else:
                                    playlist_obj = await asyncio.to_thread(
                                        make_request_playlist, plex_url_pl, plex_user, playlist_name, downloaded_tracks)
                                    if playlist_obj is not None:
                                        logger.info(f"✅ Created {plex_user}'s Plex playlist '{playlist_name}' "
                                                    f"with {len(playlist_obj.items())}/{len(downloaded_tracks)} tracks")

                            except Exception as e:
                                logger.error(f"❌ Error creating Plex playlist for user {plex_user}: {e}", exc_info=True)

                        # Skip to next URL
                        continue
                    
                    # Regular single track handling
                    artist = metadata.get('artist', '').strip()
                    title = metadata.get('title', '').strip()
                    album = metadata.get('album', '').strip()
                    source = metadata.get('source', 'unknown')
                    
                    logger.info(f"✅ Extracted from {source}: {artist} - {title}")
                    
                    if not artist or not title:
                        await private.reply(f"⚠️ Could not extract artist/title from the link.\n\nGot: Artist='{artist}', Title='{title}'")
                        continue

                    # A video titled "Album - Track" ("Zasuh Zexyixq VI Piano
                    # Collections - Qapbo's Theme") names an album, not an
                    # artist: the album's artist and track are used instead of
                    # the video's own title and channel.
                    album_track = None
                    in_album = await asyncio.to_thread(album_match.album_for_song, artist, title,
                                                       metadata.get('video_duration') or 0)
                    if in_album:
                        artist, album = in_album['artist'], in_album['album']
                        if in_album['track']:
                            title, album_track = in_album['track']['title'], in_album['track']['id']
                        metadata.update(artist=artist, title=title, album=album)
                        # The link reader's ready-made context repeats them: rebuilt below.
                        for key in ('video_title', 'raw_title', 'video_uploader',
                                    'variant_context', 'request_context', 'context_note', 'notes'):
                            metadata.pop(key, None)
                    
                    # Get the user who posted the link
                    discord_user = message.author.name
                    logger.info(f"User who posted link: {discord_user}")
                    
                    # Map Discord user to Plex user
                    plex_user = DISCORD_TO_PLEX_MAPPING.get(discord_user.lower())
                    
                    if not plex_user:
                        logger.warning(f"⚠️ Discord user '{discord_user}' not found in DISCORD_TO_PLEX_MAPPING")
                        await private.reply(f"⚠️ Your Discord user '{discord_user}' is not set up in the music system. Contact admin to add you.")
                        continue
                    
                    # Verify user's library exists
                    user_library = get_user_library(plex_user)
                    if not user_library or not os.path.exists(user_library):
                        logger.error(f"❌ Library not found for user '{plex_user}' at {user_library}")
                        await private.reply(f"❌ Library not found for user '{plex_user}'. Contact admin.")
                        continue
                    
                    # Prepare display/requested defaults; actual request_context parsing
                    # happens after we build `request_context` below so we can include
                    # metadata-derived hints (video_title/video_uploader/etc.).
                    display_artist = artist
                    display_title = title
                    requested_artist = None
                    requested_title = None

                    # Final cycle check: abort if cycle started between top guard and here
                    if CYCLE_RUNNING or _any_cycle_running_file():
                        logger.info(f"🚫 Aborting queued request — cycle started mid-processing")
                        try:
                            await message.delete()
                        except Exception:
                            pass
                        embed = discord.Embed(
                            title="🚫 Request Blocked — Download Cycle Running",
                            description=(
                                f"**{message.author.display_name}**, your request was blocked.\n\n"
                                f"A download cycle just started for **{CYCLE_USER or 'the system'}**.\n"
                                "Please resubmit once you see the cycle-complete notification. 🎵"
                            ),
                            color=discord.Color.red(),
                        )
                        embed.set_footer(text="Music AI | Requests temporarily blocked")
                        try:
                            sent = await private.send(embed=embed)
                            async with PENDING_REJECTION_LOCK:
                                PENDING_REJECTION_MESSAGES.append(sent)
                        except Exception:
                            pass
                        continue  # skip to next URL without downloading

                    # Send a temporary pending status message to keep only one final status
                    status_message = None
                    try:
                        status_message = await private.reply("⏳ Processing your request...")
                    except Exception as e:
                        logger.debug(f"Could not send interim processing status: {e}")

                    request_context = (
                        metadata.get('variant_context')
                        or metadata.get('request_context')
                        or metadata.get('context_note')
                        or metadata.get('notes')
                        or ''
                    ).strip()
                    try:
                        from link_extractor import build_request_context_text
                        if request_context:
                            # Preserve any existing metadata-derived context and
                            # append the raw user message for variant hints.
                            message_text = re.sub(r'\s+', ' ', str(message.content)).strip()
                            if message_text and 'message=' not in request_context:
                                request_context = f"{request_context}; message={message_text}"
                        else:
                            request_context = build_request_context_text(
                                message_text=message.content,
                                metadata=metadata,
                                artist=artist,
                                title=title,
                                album=album,
                            )
                    except Exception as _ctx_err:
                        logger.debug(f"Could not build request context: {_ctx_err}")

                    if album_track:
                        request_context = '; '.join(p for p in (request_context, f"deezer_track={album_track}") if p)
                    if request_context:
                        logger.info(f"📌 Built request_context: {request_context}")

                    # Parse the built request_context for explicit requested performer/title
                    def _parse_request_context_fields(req_ctx: str) -> dict:
                        parts = {}
                        if not req_ctx:
                            return parts
                        for p in re.split(r';\s*', req_ctx.strip()):
                            if '=' not in p:
                                continue
                            k, _, v = p.partition('=')
                            parts[k.strip().lower()] = v.strip()
                        return parts

                    parsed_ctx = _parse_request_context_fields(request_context)
                    if parsed_ctx.get('requested_track'):
                        rt = parsed_ctx.get('requested_track')
                        if ' - ' in rt:
                            ra, rtit = rt.split(' - ', 1)
                            display_artist = ra.strip() or display_artist
                            display_title = rtit.strip() or display_title
                            requested_artist = display_artist
                            requested_title = display_title
                        else:
                            requested_title = rt.strip()
                    elif parsed_ctx.get('video_uploader'):
                        vu = parsed_ctx.get('video_uploader')
                        if vu:
                            display_artist = vu
                            requested_artist = vu
                    elif parsed_ctx.get('video_title'):
                        vt = parsed_ctx.get('video_title')
                        if ' - ' in vt:
                            va, vtit = vt.split(' - ', 1)
                            display_artist = va.strip() or display_artist
                            display_title = vtit.strip() or display_title
                            requested_artist = display_artist
                            requested_title = display_title

                    # Record the request (now that request_context and requested_* are known)
                    tr_kwargs = {
                        'album': album,
                        'url': url,
                        'discord_user': discord_user,
                        'request_context': request_context,
                    }
                    if requested_artist:
                        tr_kwargs['requested_artist'] = requested_artist
                    if requested_title:
                        tr_kwargs['requested_title'] = requested_title

                    request_entry = track_request(
                        plex_user,
                        artist,
                        title,
                        f'music_request_{source}',
                        **tr_kwargs,
                    )

                    if requested_artist or requested_title:
                        logger.info(f"🎵 Music request queued: {artist} - {title} (requested: {requested_artist or display_artist} - {requested_title or display_title}) for user {plex_user} (from {source})")
                    else:
                        logger.info(f"🎵 Music request queued: {artist} - {title} for user {plex_user} (from {source})")

                    # Try to download immediately if downloader is available and not in use by app.py
                    download_success, download_mode, download_result = await try_immediate_download(
                        plex_user,
                        artist,
                        title,
                        album,
                        url,
                        source,
                        request_context=request_context,
                        discord_user=discord_user,
                    )
                    record_request_outcome(plex_user, request_entry, download_mode, download_result)

                    # If the downloader resolved a final artist/title, use those
                    # values for the confirmation embed instead of the original request.
                    try:
                        if isinstance(download_result, dict):
                            final_meta = download_result.get('metadata', {}) or {}
                            if final_meta.get('artist'):
                                display_artist = final_meta['artist']
                            if final_meta.get('title'):
                                display_title = final_meta['title']
                    except Exception:
                        pass

                    # Send confirmation with extracted metadata
                    embed = discord.Embed(title="🎵 Music Request Received", color=discord.Color.green())
                    embed.add_field(name="📀 Artist", value=display_artist, inline=False)
                    embed.add_field(name="🎵 Title", value=display_title, inline=False)
                    if album:
                        embed.add_field(name="💿 Album", value=album, inline=False)
                    embed.add_field(name="👤 User", value=plex_user, inline=False)
                    embed.add_field(name="🔗 Source", value=source.upper(), inline=False)
                    choices = download_result.get('choices') if isinstance(download_result, dict) else None
                    if choices:
                        embed.add_field(name="🙋 Your choice", value="\n".join(choices)[:1024], inline=False)
                    
                    if download_mode == "immediate":
                        # Download succeeded immediately
                        embed.add_field(name="✅ Status", value="✅ Downloaded immediately!", inline=False)
                        embed.add_field(name="📝 Note", value="Your track is being processed and will appear in your library shortly.", inline=False)
                        # Show which downloader/tool was used and metadata source
                        try:
                            _tool = download_result.get('download_tool') if isinstance(download_result, dict) else None
                            _meta = download_result.get('metadata', {}).get('source') if isinstance(download_result, dict) and download_result.get('metadata') else None
                            if _tool:
                                embed.add_field(name="🛠️ Tool", value=str(_tool), inline=False)
                            if _meta:
                                embed.add_field(name="📊 Metadata", value=str(_meta), inline=False)
                        except Exception:
                            pass
                        
                        # Delete the original message after successful download
                        try:
                            await message.delete()
                            logger.info(f"🗑️ Deleted music request message from {message.author}")
                        except Exception as e:
                            logger.debug(f"Could not delete message: {e}")
                    elif download_mode == "existing":
                        # Track already exists; inform the user that no download occurred
                        embed.add_field(name="ℹ️ Status", value="Track already exists — no download performed.", inline=False)
                        file_path_display = download_result.get('file_path') if isinstance(download_result, dict) and download_result.get('file_path') else 'See logs'
                        embed.add_field(name="📁 File", value=file_path_display, inline=False)
                        embed.add_field(name="🛠️ Tool", value="none", inline=False)
                        embed.add_field(name="📊 Metadata", value="existing", inline=False)
                        try:
                            await message.delete()
                            logger.info(f"🗑️ Deleted music request message from {message.author}")
                        except Exception as e:
                            logger.debug(f"Could not delete message: {e}")
                    else:
                        # If immediate download attempt returned an error, show it; otherwise show queued
                        if not download_success and isinstance(download_result, dict) and download_result.get('error'):
                            embed.add_field(name="❌ Status", value="Download failed during immediate attempt", inline=False)
                            embed.add_field(name="🧾 Error", value=download_result.get('error'), inline=False)
                        else:
                            embed.add_field(name="⏳ Status", value="⏳ Queued for next analysis cycle", inline=False)
                            embed.add_field(name="📝 Note", value="Processing will begin when app.py's analysis cycle starts. Check back in a moment!", inline=False)
                    
                    embed.set_footer(text=f"Request #{len(REQUEST_HISTORY.get(plex_user, []))}")
                    
                    if status_message:
                        try:
                            # content=None: the "⏳ Processing" text goes, only the result stays.
                            await status_message.edit(content=None, embed=embed)
                        except Exception as edit_exc:
                            logger.debug(f"Could not edit interim status message: {edit_exc}")
                            try:
                                await private.reply(embed=embed)
                            except Exception as reply_exc:
                                # Common case: original message was deleted -> 'In message_reference: Unknown message'
                                try:
                                    if isinstance(reply_exc, discord.HTTPException):
                                        logger.debug(f"Reply failed (HTTPException), falling back to channel.send: {reply_exc}")
                                except Exception:
                                    logger.debug(f"Reply failed, falling back to channel.send: {reply_exc}")

                                try:
                                    await private.send(embed=embed)
                                except Exception as send_exc:
                                    logger.error(f"Failed to send embed to channel as fallback: {send_exc}")
                    else:
                        try:
                            await private.reply(embed=embed)
                        except Exception as reply_exc:
                            # Common case: original message was deleted -> 'In message_reference: Unknown message'
                            try:
                                if isinstance(reply_exc, discord.HTTPException):
                                    logger.debug(f"Reply failed (HTTPException), falling back to channel.send: {reply_exc}")
                            except Exception:
                                logger.debug(f"Reply failed, falling back to channel.send: {reply_exc}")

                            try:
                                await private.send(embed=embed)
                            except Exception as send_exc:
                                logger.error(f"Failed to send embed to channel as fallback: {send_exc}")
                
                except Exception as e:
                    logger.error(f"❌ Error processing music request: {e}", exc_info=True)
                    err_text = f"❌ Error processing request: {str(e)}"
                    try:
                        await private.reply(err_text)
                    except Exception as reply_err:
                        try:
                            if isinstance(reply_err, discord.HTTPException):
                                logger.debug(f"Reply failed (HTTPException), sending plain message to channel: {reply_err}")
                        except Exception:
                            logger.debug(f"Reply failed, sending plain message to channel: {reply_err}")
                        try:
                            await private.send(err_text)
                        except Exception as send_err:
                            logger.error(f"Failed to send error message to channel: {send_err}")
        
            # A request may have moved the Mullvad relay to reach a
            # region-locked video; put the configured relay back.
            if geo_relay.active():
                await asyncio.get_event_loop().run_in_executor(None, geo_relay.restore)

        # Return after processing music-requests messages
        return
    
    # ═══════════════════════════════════════════════════════════════════════════════
    # SECTION 3: HANDLE COMMANDS IN ALL OTHER CHANNELS
    # ═══════════════════════════════════════════════════════════════════════════════
    
    # Process any commands in the message
    await bot.process_commands(message)
    
async def _requests_channel():
    return await _resolve_configured_channel(DISCORD_MAIN_CHANNEL, DISCORD_MAIN_CHANNEL_NAME)


def _in_requests_channel(interaction) -> bool:
    """The command was used in the requests channel or in a thread under it."""
    channel = interaction.channel
    if DISCORD_MAIN_CHANNEL:
        return DISCORD_MAIN_CHANNEL in (getattr(channel, 'id', None), getattr(channel, 'parent_id', None))
    name = getattr(getattr(channel, 'parent', None) or channel, 'name', '') or ''
    return bool(DISCORD_MAIN_CHANNEL_NAME) and name.lower() == DISCORD_MAIN_CHANNEL_NAME.lower()


@bot.event
async def on_message(message: discord.Message):
    """Link requests, without any extra step: a link posted in the requests
    channel is taken down at once and handled in the poster's private
    requests thread (created on their first request); a link posted in that
    thread is handled right there. Requests aren't taken by DM."""
    if message.author == bot.user or message.author.bot or message.guild is None:
        return
    in_requests = False
    if DISCORD_MAIN_CHANNEL:
        in_requests = message.channel.id == DISCORD_MAIN_CHANNEL
    elif DISCORD_MAIN_CHANNEL_NAME:
        in_requests = getattr(message.channel, "name", "").lower() == DISCORD_MAIN_CHANNEL_NAME.lower()
    in_own_thread = isinstance(message.channel, discord.Thread) and \
        _load_request_threads().get(str(message.author.id)) == message.channel.id
    if not (in_requests or in_own_thread):
        await bot.process_commands(message)
        return
    try:
        urls = extract_urls_from_text(message.content or "") if extract_urls_from_text else \
            re.findall(r"https?://[^\s]+", message.content or "")
    except Exception:
        urls = []
    if not urls:
        return
    if in_own_thread:
        thread = message.channel
    else:
        try:
            await message.delete()
        except Exception as exc:
            logger.debug(f"Could not take the request down from the channel: {exc}")
        thread = await _request_thread(message.channel, message.author)
        if thread is None:
            try:
                await message.channel.send(
                    f"{message.author.mention} I couldn't open your private requests thread; please tell the admin.",
                    delete_after=60, allowed_mentions=discord.AllowedMentions(users=[message.author]))
            except Exception:
                pass
            return
        await _ThreadReply(thread).send(f"📨 {message.author.mention} requested: {message.content}",
                                        suppress_embeds=True)
    await _handle_request(_RequestShim(message.author, thread, message.guild, message.content, message.id),
                          _ThreadReply(thread), requested=True)


@bot.tree.command(name="request", description="Request a song, album or playlist by link — handled in your private thread")
@app_commands.describe(link="A YouTube, Spotify, TikTok, Instagram or Shazam link")
async def request_command(interaction: discord.Interaction, link: str):
    await interaction.response.defer(ephemeral=True, thinking=True)
    own = _load_request_threads().get(str(interaction.user.id))
    channel = interaction.channel if isinstance(interaction.channel, discord.Thread) and \
        interaction.channel.id == own else None
    thread = channel or await _request_thread(await _requests_channel(), interaction.user)
    if thread is None:
        await interaction.followup.send("I couldn't open your private requests thread; please tell the admin.",
                                        ephemeral=True)
        return
    await interaction.followup.send(f"🔒 On it — follow it in your private thread: {thread.mention}", ephemeral=True)
    await _ThreadReply(thread).send(f"📨 {interaction.user.mention} requested: {link}", suppress_embeds=True)
    await _handle_request(_RequestShim(interaction.user, thread, interaction.guild, link, interaction.id),
                          _ThreadReply(thread), requested=True)


# -- followed Spotify playlists (followed_playlists.py) ----------------------------

FOLLOW_TITLE = "📌 Playlists you follow"
FOLLOW_ERROR_SECONDS = 120
_follow_moves: Dict[int, asyncio.Task] = {}
_follow_lock = asyncio.Lock()


def _follow_embed(user_id) -> Optional[discord.Embed]:
    """The list of what a listener follows, for the bottom of their thread."""
    import followed_playlists
    rows = followed_playlists.summary(user_id)
    if not rows:
        return None
    lines = []
    for p in rows:
        state = f"{p['done']} downloaded" + (f", {p['waiting']} to go" if p['waiting'] else '') \
            + (f", {p['failed']} not found" if p['failed'] else '') \
            + ('' if p['readable'] else " · can't be read on Spotify right now")
        lines.append(f"• [{p['name']}]({p['url']}) — {state}")
    embed = discord.Embed(title=FOLLOW_TITLE, description="\n".join(lines)[:4000], color=discord.Color.green())
    embed.set_footer(text="Every song in them is downloaded, also the ones added later, and counts as a song you "
                          "like. No Plex playlist is made. /unfollow_playlist stops following one.")
    return embed


async def _thread_by_id(thread_id):
    if not thread_id:
        return None
    thread = bot.get_channel(int(thread_id))
    if thread is None:
        try:
            thread = await bot.fetch_channel(int(thread_id))
        except Exception:
            return None
    return thread


async def _show_follows(user_id, move: bool = True) -> None:
    """The list of followed playlists, pinned as the last message of the
    listener's private thread: edited in place while it is the last one (or
    when `move` is False), posted again at the bottom otherwise, and removed
    once they follow nothing."""
    import followed_playlists
    thread_id, notice_id = followed_playlists.notice_of(user_id)
    thread = await _thread_by_id(thread_id)
    if thread is None:
        return
    async with _follow_lock:
        embed = _follow_embed(user_id)
        notice = None
        if notice_id:
            try:
                notice = await thread.fetch_message(int(notice_id))
            except Exception:
                notice = None
        if notice is not None:
            last = embed is not None and (not move or (await _newest_message_ids(thread, 1)) == [notice.id])
            if last:
                if _cycle_status_embed_changed(notice, embed):
                    await notice.edit(embed=embed)
                return
            try:
                if getattr(notice, 'pinned', False):
                    await notice.unpin(reason="Posting the list at the bottom")
                await notice.delete()
            except Exception as exc:
                logger.debug(f"Could not take the old list of followed playlists down: {exc}")
        if embed is None:
            followed_playlists.remember_notice(user_id, None)
            return
        try:
            message = await thread.send(embed=embed)
        except Exception as exc:
            logger.warning(f"Could not show the followed playlists in thread {thread_id}: {exc}")
            return
        followed_playlists.remember_notice(user_id, message.id)
        await _pin_message(message)


async def _move_follows_later(user_id, delay: float = 10.0) -> None:
    await asyncio.sleep(delay)
    await _show_follows(user_id)


@bot.listen('on_message')
async def _keep_follows_last(message: discord.Message) -> None:
    """Something new in a listener's thread: their list of followed playlists
    goes back to the bottom, once a burst of messages is over."""
    if not isinstance(message.channel, discord.Thread) or message.type == discord.MessageType.pins_add:
        return
    if bot.user is not None and message.author.id == bot.user.id and message.embeds \
            and message.embeds[0].title == FOLLOW_TITLE:
        return
    import followed_playlists
    owner = next((uid for uid, me in followed_playlists.load().items()
                  if me.get('thread_id') == message.channel.id and me.get('playlists')), None)
    if owner is None:
        return
    earlier = _follow_moves.get(message.channel.id)
    if earlier is not None and not earlier.done():
        earlier.cancel()
    _follow_moves[message.channel.id] = asyncio.create_task(_move_follows_later(owner))


async def _read_spotify_playlist(link: str) -> Optional[dict]:
    """The playlist's name and songs, or None when it can't be read (a broken
    link, or a private playlist)."""
    if not extract_link_metadata:
        return None
    try:
        metadata = await asyncio.wait_for(extract_link_metadata(link, ''), timeout=90)
    except Exception as exc:
        logger.info(f"Spotify playlist not read ({link}): {exc}")
        return None
    if not metadata or metadata.get('type') != 'playlist' or not metadata.get('tracks'):
        return None
    return metadata


@bot.tree.command(name="follow_playlist",
                  description="Follow a public Spotify playlist: all its songs are downloaded, also the ones added later")
@app_commands.describe(link="A link to a public Spotify playlist")
async def follow_playlist_command(interaction: discord.Interaction, link: str):
    import followed_playlists
    await interaction.response.defer(ephemeral=True, thinking=True)
    plex_user = DISCORD_TO_PLEX_MAPPING.get(interaction.user.name.lower())
    if not plex_user:
        await interaction.followup.send("❌ Your Discord account isn't set up in the music system; please ask the admin.",
                                        ephemeral=True)
        return
    own = _load_request_threads().get(str(interaction.user.id))
    thread = interaction.channel if isinstance(interaction.channel, discord.Thread) and \
        interaction.channel.id == own else await _request_thread(await _requests_channel(), interaction.user)
    if thread is None:
        await interaction.followup.send("I couldn't open your private requests thread; please tell the admin.",
                                        ephemeral=True)
        return
    pid = followed_playlists.playlist_id(link)
    metadata = await _read_spotify_playlist(f"https://open.spotify.com/playlist/{pid}") if pid else None
    if metadata is None:
        text = ("⚠️ This playlist can't be followed: the link is broken, or the playlist is private. "
                "Only public Spotify playlists can be followed.")
        try:
            await thread.send(f"{text}\n<{link}>", delete_after=FOLLOW_ERROR_SECONDS, suppress_embeds=True)
        except Exception as exc:
            logger.debug(f"Could not post the follow error: {exc}")
        await interaction.followup.send(text, ephemeral=True)
        return
    name = metadata.get('name') or 'Spotify playlist'
    already, songs = followed_playlists.follow(interaction.user.id, plex_user, thread.id, link, name,
                                               metadata['tracks'])
    if already:
        await interaction.followup.send(f"You already follow **{name}**.", ephemeral=True)
        await _show_follows(interaction.user.id)
        return
    logger.info(f"📌 {plex_user} follows the Spotify playlist '{name}' ({songs} songs)")
    await thread.send(f"📌 {interaction.user.mention} now follows **{name}**: its {songs} songs are downloaded in "
                      "the background, and every song added to it later. They join the library as songs you like; "
                      "no Plex playlist is made.", suppress_embeds=True)
    await interaction.followup.send(f"📌 Following **{name}**. Everything about it is in your private thread: "
                                    f"{thread.mention}", ephemeral=True)
    await _show_follows(interaction.user.id)
    asyncio.create_task(_follow_once())


@bot.tree.command(name="unfollow_playlist", description="Stop following a Spotify playlist (its songs stay)")
@app_commands.describe(playlist="One of the playlists you follow")
async def unfollow_playlist_command(interaction: discord.Interaction, playlist: str):
    import followed_playlists
    await interaction.response.defer(ephemeral=True)
    pid = playlist
    if pid not in {p['id'] for p in followed_playlists.summary(interaction.user.id)}:
        pid = next((p['id'] for p in followed_playlists.summary(interaction.user.id)
                    if p['name'].casefold() == playlist.casefold()), followed_playlists.playlist_id(playlist) or '')
    name = followed_playlists.unfollow(interaction.user.id, pid) if pid else None
    if not name:
        await interaction.followup.send("You don't follow that playlist.", ephemeral=True)
        return
    logger.info(f"📌 {interaction.user.name} stopped following '{name}'")
    await interaction.followup.send(f"Stopped following **{name}**. The songs it brought stay in the library.",
                                    ephemeral=True)
    await _show_follows(interaction.user.id)


@unfollow_playlist_command.autocomplete('playlist')
async def _followed_choices(interaction: discord.Interaction, current: str):
    import followed_playlists
    return [app_commands.Choice(name=p['name'][:100], value=p['id'])
            for p in followed_playlists.summary(interaction.user.id)
            if (current or '').casefold() in p['name'].casefold()][:25]


_follow_running = False


async def _follow_once() -> None:
    """Read again the followed playlists that are due, then download the songs
    still waiting, one at a time, until a download cycle needs the downloader
    or Deezer's sign-in has expired (the next run goes on)."""
    global _follow_running
    import followed_playlists
    if _follow_running:
        return
    _follow_running = True
    touched, libraries = set(), set()
    try:
        for user_id, pid, link in followed_playlists.due():
            metadata = await _read_spotify_playlist(link)
            new = followed_playlists.refreshed(user_id, pid, (metadata or {}).get('name'),
                                               metadata['tracks'] if metadata else None)
            if new:
                logger.info(f"📌 A followed playlist has {new} new song(s)")
            touched.add(user_id)
        for n, (user_id, plex_user, pid, key, song) in enumerate(followed_playlists.waiting(), 1):
            if CYCLE_RUNNING or _any_cycle_running_file() or os.path.exists(_ARL_STALE_FLAG):
                break
            ok, mode, result = await try_immediate_download(
                plex_user, song['artist'], song['title'], song.get('album') or '', None, 'spotify_followed',
                request_context=playlist_track_context('spotify', song))
            if not ok and result is None:       # nothing was tried: the downloader is taken
                break
            file = result.get('file_path') if isinstance(result, dict) else ''
            followed_playlists.settled(user_id, pid, key, bool(ok or mode == 'existing'), file or '')
            touched.add(user_id)
            libraries.add(plex_user)
            if n % 10 == 0:
                await _show_follows(user_id, move=False)
    except Exception as exc:
        logger.warning(f"Followed playlists not brought up to date: {exc}")
    finally:
        _follow_running = False
    for plex_user in libraries:
        await refresh_plex_library(plex_user)
    for user_id in touched:
        await _show_follows(user_id, move=False)


@tasks.loop(minutes=15)
async def follow_playlists() -> None:
    await _follow_once()


# -- pinned albums and artists (pins.py) -------------------------------------------

_pins_running = False
_pins_wanted = asyncio.Event()                  # somebody just let their pins be read


def _pins_sync() -> None:
    """Read everybody's pins, work out what they lack, and have Lidarr monitor
    the pinned artists alone."""
    import pins
    from lidarr_artists import LidarrArtists
    from lidarr_catalog import lidarr_for_user
    import plex_auth
    from plexapi.server import PlexServer
    order, clients = pins.everyone(), {}

    def lidarr_for(user: str):
        instance = lidarr_for_user(order.index(user) if user in order else 0)
        if instance is None:
            return None
        return clients.setdefault(instance, LidarrArtists(*instance))

    server = PlexServer(os.environ['PLEX_URL'], plex_auth.admin_token(), timeout=120)
    section = server.library.section(music_section_name())
    result = pins.sync(section, server.machineIdentifier, lidarr_for, os.environ.get('LIDARR_ROOT_FOLDER', '/music/albums'))
    pins.keep_lidarr_to_pins(lidarr_for, changed=bool(result['new'] or result['gone']))
    import pinned_playlists
    pinned_playlists.look(lambda user: requester_server(os.environ['PLEX_URL'], user))


def _pinned_playlist_plan(plex_user: str, pin_id: str) -> Optional[dict]:
    import pinned_playlists
    server = requester_server(os.environ['PLEX_URL'], plex_user)
    if server is None:
        return None
    return pinned_playlists.plan(plex_user, pin_id, server, server.library.section(music_section_name()))


def _pins_must_wait(plex_user: Optional[str] = None) -> bool:
    """A download cycle runs, Deezer's sign-in has expired or, for this
    listener's folder, the disk is nearly full."""
    import pins
    if CYCLE_RUNNING or _any_cycle_running_file() or os.path.exists(_ARL_STALE_FLAG):
        return True
    if plex_user is None or pins.room_left(get_user_albums_dir(plex_user) or os.environ.get('ALBUM_DIR') or '/music'):
        return False
    logger.warning(f"📌 Less than {pins.MIN_FREE_GB} GB free: pinned music waits")
    return True


async def _first_download(plex_user: str, songs: List[dict], source: str):
    """The first of these ideas that downloads, on probation: (song, file);
    None when none did, False when nothing was tried as the downloader is taken."""
    import library_state
    for song in songs:
        ok, mode, result = await try_immediate_download(
            plex_user, song['artist'], song['title'], song['album'], None, source,
            request_context=playlist_track_context(source, song), pick=True)
        if not ok and result is None:
            return False
        file = (result or {}).get('file_path') or ''
        if ok and mode != 'existing' and file:
            library_state.mark(file, library_state.PROBATION)
            return song, file
    return None


async def _grow_pinned_playlists() -> None:
    """One new song for each pinned playlist whose turn it is today."""
    import pinned_playlists
    for plex_user, pin_id in pinned_playlists.due():
        if _pins_must_wait(plex_user):
            return
        try:
            today = await asyncio.to_thread(_pinned_playlist_plan, plex_user, pin_id)
        except Exception as exc:
            logger.warning(f"📌 No song found for a pinned playlist: {exc}")
            today = None
        if today is None:
            continue
        got = await _first_download(plex_user, today['songs'], 'pinned')
        if got is False:
            return
        if got is None:
            pinned_playlists.settled(plex_user, pin_id)
            logger.info(f"📌 No new song for '{today['home']}' today")
            continue
        song, file = got
        pinned_playlists.settled(plex_user, pin_id, song, file)
        pinned_playlists.put(plex_user, today, file)
        logger.info(f"📌 '{today['home']}' gets {song['artist']} - {song['title']} (like {song['like'][0]} - "
                    f"{song['like'][1]}, {song['seeds']} of its songs lead to it)")


def _explore_ideas(plex_user: str) -> List[dict]:
    import explore
    import plex_auth
    from plexapi.server import PlexServer
    server = PlexServer(os.environ['PLEX_URL'], plex_auth.admin_token(), timeout=120)
    return explore.ideas(plex_user, server.library.section(music_section_name()))


async def _explore_once() -> None:
    """The new song of the night for each listener's "Explore Different Taste"
    (explore.py), of a kind of music they have hardly tried."""
    import explore
    for plex_user in explore.due():
        if _pins_must_wait(plex_user):
            return
        kind = explore.load()[plex_user]['next']['kind']
        try:
            songs = await asyncio.to_thread(_explore_ideas, plex_user)
        except Exception as exc:
            logger.warning(f"🌱 No new song looked for for {plex_user}: {exc}")
            continue
        got = await _first_download(plex_user, songs, 'explore')
        if got is False:
            return
        if got is None:
            explore.settled(plex_user, kind)
            logger.info(f"🌱 No new {kind} song for {plex_user} tonight")
            continue
        song, file = got
        explore.settled(plex_user, kind, song, file)
        why = f"like {song['like'][0]} - {song['like'][1]}" if song['seeds'] else 'well known'
        logger.info(f"🌱 {plex_user}'s '{explore.playlist_name()}' gets {song['artist']} - {song['title']} ({kind}, {why})")


@tasks.loop(minutes=15)
async def explore_music() -> None:
    try:
        await _explore_once()
    except Exception as exc:
        logger.warning(f"🌱 New songs to explore not looked for: {exc}")


async def _pins_once() -> None:
    """Look at the pins, then download the songs they lack one at a time, until
    a download cycle needs the downloader, Deezer's sign-in has expired or the
    disk is nearly full (the next run goes on). The pins are read again along
    the way: a long catalogue stops when its artist is unpinned."""
    global _pins_running
    import pins
    if _pins_running:
        return
    _pins_running = True
    libraries, tried = set(), set()
    try:
        await asyncio.to_thread(_pins_sync)
        await _grow_pinned_playlists()
        read = time.monotonic()
        while True:
            if _pins_must_wait():
                break
            if _pins_wanted.is_set() or time.monotonic() - read >= pins.CHECK_MINUTES * 60:
                _pins_wanted.clear()
                await asyncio.to_thread(_pins_sync)
                await _grow_pinned_playlists()
                read = time.monotonic()
            found = pins.next_song(skip=tried)
            if found is None:
                break
            plex_user, pin_id, key, song = found
            if _pins_must_wait(plex_user):
                break
            ok, mode, result = await try_immediate_download(
                plex_user, song['artist'], song['title'], song.get('album') or '', None, 'pinned',
                request_context=playlist_track_context('pinned', song))
            if not ok and result is None:       # nothing was tried: the downloader is taken
                break
            tried.add((plex_user, pin_id, key))
            pins.settled(plex_user, pin_id, key, bool(ok or mode == 'existing'))
            libraries.add(plex_user)
    except Exception as exc:
        logger.warning(f"Pinned music not brought up to date: {exc}")
    finally:
        _pins_running = False
    for plex_user in libraries:
        await refresh_plex_library(plex_user)


@tasks.loop(minutes=15)
async def pinned_music() -> None:
    await _pins_once()


def _pins_embed(plex_user: str) -> discord.Embed:
    """What a listener has pinned, and how far it is."""
    import pins
    lines = []
    for p in pins.summary(plex_user):
        if p['type'] == 'playlist':
            state = 'being looked at' if not p['looked'] else p['note'] or (
                'one new song a night' + (f" in **{p['home']}**" if p['home'] else '')
                + (f" ({p['grown']} so far, last: {p['last']})" if p['grown'] else ''))
            lines.append(f"🎶 **{p['name']}** · {state}")
            continue
        if not p['looked']:
            state = 'being looked at'
        elif p['note']:
            state = p['note']
        elif p['lidarr']:
            state = f"{p['here']} songs here, Lidarr is getting the rest"
        elif p['to_get']:
            state = f"{p['here'] + p['got']} songs here, {p['to_get']} to go"
        else:
            state = 'complete' if not p['failed'] else f"{p['here'] + p['got']} songs here"
        lines.append(f"{'💿' if p['type'] == 'album' else '🎤'} **{p['name']}** · {state}"
                     + (f", {p['failed']} not found" if p['failed'] else ''))
    embed = discord.Embed(title="📌 Your pins", color=discord.Color.green(), description=(
        "\n".join(lines) or "Nothing is pinned. Open an album, artist or playlist in Plexamp, tap ⋯ and choose **Pin to Home**.")[:4000])
    embed.set_footer(text="A pinned album is completed, a pinned artist's whole catalogue is downloaded, a pinned "
                          "playlist gets one new song a night. "
                          "Unpinning stops it; the songs already here stay.")
    return embed


class _PinsAccess(discord.ui.View):
    """Under the pins of a listener who allowed them to be read: the way back."""

    def __init__(self, plex_user: str):
        super().__init__(timeout=600)
        self.plex_user = plex_user

    @discord.ui.button(label="Stop reading my pins", style=discord.ButtonStyle.secondary)
    async def stop(self, interaction: discord.Interaction, _button: discord.ui.Button):
        import pins
        await interaction.response.defer(ephemeral=True)
        confirmed = await asyncio.to_thread(pins.forget, self.plex_user)
        logger.info("📌 A listener no longer lets their pins be read")
        await interaction.edit_original_response(
            content="Done: MusicAI gave its access back to Plex and forgot your pins. `/pins` allows it again." if confirmed
            else "MusicAI forgot your pins and no longer reads them, but Plex didn't confirm that the access is gone. "
                 "It is tried again by itself; to be sure now, remove **MusicAI pins** in your Plex account under "
                 "*Authorized Devices*.", embed=None, view=None)


async def _wait_for_pins_access(interaction: discord.Interaction, sign_in: dict, plex_user: str) -> None:
    """After the sign-in link: tell the listener how it went."""
    import pins
    outcome, until = 'expired', time.monotonic() + 600
    while time.monotonic() < until:
        await asyncio.sleep(4)
        try:
            outcome = await asyncio.to_thread(pins.finish_sign_in, sign_in, plex_user)
        except Exception as exc:
            logger.debug(f"Plex sign-in not checked: {type(exc).__name__}")
            continue
        if outcome != 'waiting':
            break
    text = {'allowed': "✅ Thank you. Your pins are read from now on; `/pins` shows how far they are.",
            'other': "That was another Plex account than the one you listen with here, so nothing was kept. "
                     "Use `/pins` again and sign in with your own.",
            'other, not given back': "That was another Plex account than the one you listen with here. It isn't used, but "
                                     "Plex didn't confirm that the access is gone yet; it is tried again by itself. To be "
                                     "sure now, remove **MusicAI pins** in that account under *Authorized Devices*."}.get(
        outcome, "The sign-in ran out. Use `/pins` again whenever you like.")
    try:
        await interaction.edit_original_response(content=text, view=None)
    except Exception as exc:
        logger.debug(f"Could not say how the sign-in went: {exc}")
    if outcome == 'allowed':
        logger.info("📌 A listener lets their pins be read")
        _pins_wanted.set()
        await _pins_once()


@bot.tree.command(name="pins", description="What you pinned in Plexamp (albums, artists, playlists), and how far it is")
async def pins_command(interaction: discord.Interaction):
    import pins
    await interaction.response.defer(ephemeral=True, thinking=True)
    plex_user = DISCORD_TO_PLEX_MAPPING.get(interaction.user.name.lower())
    if not plex_user or not pins.ENABLED:
        await interaction.followup.send("❌ Your Discord account isn't set up in the music system; please ask the admin."
                                        if not plex_user else "Pinned music is switched off here.", ephemeral=True)
        return
    owner = pins.is_owner(plex_user)
    if owner or pins.may_read(plex_user):
        await interaction.followup.send(embed=_pins_embed(plex_user), ephemeral=True,
                                        **({} if owner else {'view': _PinsAccess(plex_user)}))
        return
    try:
        sign_in = await asyncio.to_thread(pins.start_sign_in)
    except Exception as exc:
        logger.warning(f"Plex gave no sign-in: {type(exc).__name__}")
        await interaction.followup.send("Plex isn't answering. Try again in a moment.", ephemeral=True)
        return
    view = discord.ui.View()
    view.add_item(discord.ui.Button(label="Sign in with Plex", url=sign_in['address']))
    await interaction.followup.send(
        "**Pin an album in Plexamp and it gets completed; pin an artist and their whole catalogue is downloaded; pin a "
        "playlist and it gets one new song a night.**\n"
        "Your pins are in your own Plex account, so this works once you allow it: sign in with Plex below, one time.\n"
        "-# Plex has no smaller permission than your whole account. MusicAI only ever reads your pins with it, never "
        "sees your password, and `/pins` has a button that gives the access back.", view=view, ephemeral=True)
    asyncio.create_task(_wait_for_pins_access(interaction, sign_in, plex_user))


_AIPL_DELETE = "aipl:delete"
_AIPL_CONFIRM = "aipl:confirm:"


async def _post_ai_playlist(interaction: discord.Interaction, result: Dict) -> discord.Message:
    """The playlist made for everyone, posted in the requests channel for
    everyone to see, where it stays (the channel's tidying leaves it). Its
    Delete button is for its creator and the admin. An earlier post of the
    same title (the same words asked again) is replaced."""
    import ai_playlist_posts
    channel = interaction.channel
    for old in ai_playlist_posts.same_title(result['title'], channel.id):
        ai_playlist_posts.remove(old)
        try:
            await (await channel.fetch_message(old)).delete()
        except discord.NotFound:
            pass
        except Exception as exc:
            logger.debug(f"Could not remove the earlier post of '{result['title']}': {exc}")
    owners = result.get('owners') or []
    songs = [f"{i}. {artist} — {title}" for i, (artist, title) in enumerate(result['songs'], 1)]
    description = (f"Made for everyone by {interaction.user.mention}: {len(result['songs'])} songs, in "
                   f"{'everyone' if len(owners) != 1 else 'one person'}'s Plex and Plexamp playlists "
                   "(each copy without the songs its owner rated 1★).\n\n" + "\n".join(songs))
    if len(description) > 4000:
        description = description[:3990].rsplit("\n", 1)[0] + "\n…"
    embed = discord.Embed(title=f"🎧 {result['title']}", description=description, color=discord.Color.purple())
    embed.set_footer(text=f"Only {interaction.user.display_name} or the admin can delete it; "
                          "that removes it from everyone's Plex too.")
    view = discord.ui.View(timeout=None)
    view.add_item(discord.ui.Button(label="Delete", emoji="🗑️", style=discord.ButtonStyle.danger,
                                    custom_id=_AIPL_DELETE))
    message = await channel.send(embed=embed, view=view, allowed_mentions=discord.AllowedMentions.none())
    ai_playlist_posts.add(message.id, result['title'], channel.id, interaction.user.id, interaction.user.name, owners)
    logger.info(f"🎧 Posted '{result['title']}' for everyone (message {message.id}, {len(owners)} owner(s))")
    return message


def _owner_servers(owners) -> Dict[str, object]:
    """{Plex user: their own Plex connection, None when it can't be had}."""
    plex_url = os.environ.get('PLEX_URL', '').strip()
    servers = {}
    for owner in owners or []:
        try:
            servers[owner] = requester_server(plex_url, owner) if plex_url else None
        except Exception as exc:
            logger.debug(f"No Plex connection as {owner}: {exc}")
            servers[owner] = None
    return servers


async def _delete_ai_playlist(message_id: int, record: Dict, delete_message: bool = True) -> list:
    """Delete an AI playlist made for everyone: from every owner's Plex
    account and, unless it is already gone, its post. Returns the owners whose
    copy is gone."""
    import ai_playlist_memory
    import ai_playlist_posts
    ai_playlist_posts.remove(message_id)          # first: the post's own deletion then finds nothing to do
    ai_playlist_memory.forget(record['title'], record.get('owners') or [])   # deleted by MusicAI, not by its owners
    gone = await asyncio.to_thread(
        lambda: ai_playlist_posts.delete_copies(_owner_servers(record.get('owners')), record['title']))
    if delete_message:
        try:
            channel = bot.get_channel(record['channel_id']) or await bot.fetch_channel(record['channel_id'])
            await (await channel.fetch_message(message_id)).delete()
        except discord.NotFound:
            pass
        except Exception as exc:
            logger.warning(f"Could not delete the post of '{record['title']}': {exc}")
    logger.info(f"🗑️ Deleted '{record['title']}' from {len(gone)} of {len(record.get('owners') or [])} Plex account(s)")
    return gone


@bot.listen('on_interaction')
async def _on_ai_playlist_button(interaction: discord.Interaction) -> None:
    """The Delete button of an AI playlist made for everyone: its creator or
    the admin confirms, then it is deleted from everyone's Plex and the channel."""
    if interaction.type != discord.InteractionType.component:
        return
    custom_id = str((interaction.data or {}).get('custom_id', ''))
    if custom_id != _AIPL_DELETE and not custom_id.startswith(_AIPL_CONFIRM):
        return
    import ai_playlist_posts
    message_id = interaction.message.id if custom_id == _AIPL_DELETE else int(custom_id[len(_AIPL_CONFIRM):] or 0)
    record = ai_playlist_posts.get(message_id)
    if record is None:
        await interaction.response.send_message("This playlist is already gone.", ephemeral=True)
        return
    if not ai_playlist_posts.may_delete(record, interaction.user.id, _is_admin(interaction)):
        await interaction.response.send_message(
            f"Only {record.get('creator') or 'the person who made it'} or the admin can delete **{record['title']}**.",
            ephemeral=True)
        return
    if custom_id == _AIPL_DELETE:
        view = discord.ui.View(timeout=120)
        view.add_item(discord.ui.Button(label="Delete it", style=discord.ButtonStyle.danger,
                                        custom_id=f"{_AIPL_CONFIRM}{message_id}"))
        await interaction.response.send_message(
            f"Delete **{record['title']}** from everyone's Plex ({len(record.get('owners') or [])} account(s)) "
            "and from this channel?", view=view, ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    gone = await _delete_ai_playlist(message_id, record)
    await interaction.followup.send(f"🗑️ Deleted **{record['title']}** from {len(gone)} Plex account(s) and from "
                                    "the channel.", ephemeral=True)


@bot.listen('on_raw_message_delete')
async def _on_ai_playlist_post_deleted(payload: discord.RawMessageDeleteEvent) -> None:
    """A post of an AI playlist made for everyone was deleted in Discord: the
    playlist goes from everyone's Plex too."""
    import ai_playlist_posts
    record = ai_playlist_posts.get(payload.message_id)
    if record is not None:
        logger.info(f"🗑️ The post of '{record['title']}' was deleted in Discord")
        await _delete_ai_playlist(payload.message_id, record, delete_message=False)


@bot.listen('on_raw_bulk_message_delete')
async def _on_ai_playlist_posts_deleted(payload: discord.RawBulkMessageDeleteEvent) -> None:
    import ai_playlist_posts
    for message_id in payload.message_ids:
        record = ai_playlist_posts.get(message_id)
        if record is not None:
            await _delete_ai_playlist(message_id, record, delete_message=False)


@tasks.loop(minutes=30)
async def check_ai_playlist_posts() -> None:
    """Keep the posts and Plex in step: a post deleted while the bot was away
    takes the playlist from everyone's Plex; a playlist no owner has in Plex
    any more takes its post from the channel."""
    import ai_playlist_posts
    for message_id, record in list(ai_playlist_posts.load().items()):
        message_id = int(message_id)
        try:
            channel = bot.get_channel(record['channel_id']) or await bot.fetch_channel(record['channel_id'])
            message = await channel.fetch_message(message_id)
        except discord.NotFound:
            logger.info(f"🗑️ The post of '{record['title']}' is gone from Discord")
            await _delete_ai_playlist(message_id, record, delete_message=False)
            continue
        except Exception as exc:
            logger.debug(f"Post of '{record.get('title')}' not checked: {exc}")
            continue
        has = await asyncio.to_thread(
            lambda: ai_playlist_posts.anyone_has(_owner_servers(record.get('owners')), record['title']))
        if has is False:
            ai_playlist_posts.remove(message_id)
            try:
                await message.delete()
            except Exception as exc:
                logger.debug(f"Could not delete the post of '{record['title']}': {exc}")
            logger.info(f"🗑️ Nobody has '{record['title']}' in Plex any more: its post is removed")


# -- the year in music (wrapped.py, wrapped_site.py) --------------------------------

@tasks.loop(minutes=15)
async def check_wrapped() -> None:
    """In December, draw every listener's year in music and send each of them
    the link to theirs once, in their private thread."""
    try:
        await _send_wrap_ups(datetime.now())
    except Exception as exc:
        logger.warning(f"🎁 The year in music could not be sent: {exc}")


@check_wrapped.before_loop
async def _serve_wrap_ups() -> None:
    """The site is served from the first start on, all year: last December's
    wrap-up can still be seen."""
    await bot.wait_until_ready()
    if wrapped.public_url():
        try:
            wrapped_site.serve()
            logger.info(f"🎁 The year in music is served on port {wrapped.port()}")
        except OSError as exc:
            logger.warning(f"🎁 The year in music can't be served on port {wrapped.port()}: {exc}")


async def _send_wrap_ups(now: datetime) -> None:
    year = wrapped.year_due(now) if wrapped.public_url() else None
    plex_url = os.environ.get('PLEX_URL', '').strip()
    channel = await _requests_channel() if year and plex_url else None
    if channel is None:
        return
    members = {}
    for handle, plex_user in DISCORD_TO_PLEX_MAPPING.items():
        member = _member_by_account(channel.guild, handle)
        if member is not None:
            members.setdefault(plex_user, member)
    admin = next(iter(DISCORD_TO_PLEX_MAPPING.values()), '')

    def connect():
        server = requester_server(plex_url, admin)
        return server, find_music_section(server)

    names = {user: member.display_name for user, member in members.items()}
    records = await asyncio.to_thread(wrapped.refresh, year, names, admin, connect, now)
    for user, record in records.items():
        if not record.get('key'):
            continue
        try:
            if not record.get('sent') and wrapped.may_send(now):
                await _send_wrap_up(channel, members[user], user, record, year, now)
            elif record.get('sent') and record['sent'].get('key') != record['key']:
                await _relink_wrap_up(user, record, year)
        except Exception as exc:
            logger.warning(f"🎁 {user}'s {year} in music could not be sent: {exc}")


def _wrap_up_message(link: str, year: int) -> Dict:
    view = discord.ui.View(timeout=None)
    view.add_item(discord.ui.Button(style=discord.ButtonStyle.link, label=f"See my {year}", emoji="🎧", url=link))
    embed = discord.Embed(
        title=f"🎁 Your {year} in music is here", url=link, color=discord.Color.purple(),
        description="The songs you played most, the artists you kept coming back to, and the days you wouldn't stop.\n"
                    "**Sign in with Plex and press play.** 🔊")
    embed.set_footer(text="This link is yours alone.")
    return {'embed': embed, 'view': view}


async def _send_wrap_up(channel, member, user: str, record: Dict, year: int, now: datetime) -> None:
    """Send a listener the link to their year, in their private thread."""
    link = wrapped.link(record)
    if not await asyncio.to_thread(wrapped_site.reachable, link):
        logger.warning("🎁 The year in music waits: its links don't open at WRAPPED_PUBLIC_URL")
        return
    thread = await _request_thread(channel, member)
    if thread is None:
        return
    sent = await thread.send(member.mention, **_wrap_up_message(link, year))
    wrapped.mark_sent(year, user, {'thread': thread.id, 'message': sent.id, 'key': record['key'],
                                   'at': now.isoformat(timespec='seconds')})
    logger.info(f"🎁 {user} was sent their {year} in music")


async def _relink_wrap_up(user: str, record: Dict, year: int) -> None:
    """Put a listener's new link in the message they were sent: an edit
    notifies nobody. One its reader deleted stays deleted."""
    sent = record['sent']
    try:
        thread = bot.get_channel(sent['thread']) or await bot.fetch_channel(sent['thread'])
        message = await thread.fetch_message(sent['message'])
        await message.edit(**_wrap_up_message(wrapped.link(record), year))
    except discord.NotFound:
        pass
    wrapped.mark_sent(year, user, dict(sent, key=record['key']))


def _ai_playlist_for_everyone(interaction) -> bool:
    """/ai_playlist used in the requests channel itself, where everyone sees
    it, makes the playlist for everyone; in the asker's own thread (or
    anywhere else) only for them."""
    channel = interaction.channel
    if isinstance(channel, discord.Thread):
        return False
    if DISCORD_MAIN_CHANNEL:
        return getattr(channel, 'id', None) == DISCORD_MAIN_CHANNEL
    return bool(DISCORD_MAIN_CHANNEL_NAME) and (getattr(channel, 'name', '') or '').lower() == DISCORD_MAIN_CHANNEL_NAME.lower()


@bot.tree.command(name="ai_playlist", description="An AI playlist from the library: for everyone in the channel, just for you in your thread")
@app_commands.describe(description="What it should be, e.g. 'calm piano for studying' or '2000s hip hop road trip'",
                       songs="How many songs (25 if left out)")
async def ai_playlist_command(interaction: discord.Interaction, description: str, songs: Optional[int] = None):
    """A playlist filled by the local AI from the library's own songs
    (ai_playlist.py): used in the requests channel, on every user's Plex
    account (each without the songs they rated 1★); in the asker's own
    thread, on their account only."""
    import ai_playlist
    await interaction.response.defer(ephemeral=True, thinking=True)
    plex_user = DISCORD_TO_PLEX_MAPPING.get(interaction.user.name.lower())
    plex_url = os.environ.get('PLEX_URL', '').strip()
    if not plex_user or not plex_url:
        await interaction.followup.send("❌ Your Discord account isn't set up in the music system; please ask the admin.",
                                        ephemeral=True)
        return
    everyone = _ai_playlist_for_everyone(interaction)
    logger.info(f"🎧 /ai_playlist from {interaction.user.name} ({plex_user}, "
                f"{'for everyone' if everyone else 'for them'}): {description!r}")

    def build():
        server = requester_server(plex_url, plex_user)
        section = find_music_section(server) if server is not None else None
        if section is None:
            return {'ok': False, 'songs': [], 'message': "I couldn't reach your Plex library; please try again later."}
        if not everyone:
            return ai_playlist.make(server, section, description, songs, user=plex_user)
        listeners = {}
        for user in dict.fromkeys(DISCORD_TO_PLEX_MAPPING.values()):
            listeners[user] = server if user == plex_user else requester_server(plex_url, user)
        return ai_playlist.make_for_everyone(listeners, section, description, songs)

    try:
        result = await asyncio.to_thread(build)
    except Exception as exc:
        logger.warning(f"/ai_playlist failed for {plex_user}: {exc}")
        result = {'ok': False, 'songs': [], 'message': "Something went wrong making the playlist; please try again."}
    if everyone and result['ok']:
        try:
            posted = await _post_ai_playlist(interaction, result)
            await interaction.followup.send(f"🎧 Made **{result['title']}** for everyone: {posted.jump_url}",
                                            ephemeral=True)
            return
        except Exception as exc:
            logger.warning(f"Could not post '{result['title']}' in the channel: {exc}")
    text = ("🎧 " if result['ok'] else "⚠️ ") + result['message']
    if result['songs']:
        listed = [f"{i}. {artist} — {title}" for i, (artist, title) in enumerate(result['songs'][:10], 1)]
        more = len(result['songs']) - len(listed)
        text += "\n\n" + "\n".join(listed) + (f"\n…and {more} more" if more > 0 else '')
    await interaction.followup.send(text[:1990], ephemeral=True)


@bot.tree.command(name="library_status", description="Check library status for your Plex account")
async def library_status(interaction: discord.Interaction):
    """Show library statistics for the requesting user's Plex account."""
    discord_user = interaction.user.name
    logger.debug(f"📊 /library_status invoked by {discord_user}")

    # Block if a cleanup is running
    try:
        if await block_interaction_if_cleanup(interaction):
            return
    except Exception:
        logger.debug("Error while checking cleanup state for interaction")
    
    # Map Discord user to Plex user
    plex_user = DISCORD_TO_PLEX_MAPPING.get(discord_user.lower())
    
    if not plex_user:
        logger.warning(f"⚠️ Discord user '{discord_user}' not found in DISCORD_TO_PLEX_MAPPING")
        await interaction.response.send_message(
            f"❌ Your Discord user '{discord_user}' is not set up in the music system.\nPlease contact admin to add you.",
            ephemeral=True
        )
        return
    
    # Discord drops a command not answered within three seconds: answer
    # first, then count (a walk of the whole library) off the event loop.
    await interaction.response.defer(ephemeral=True, thinking=True)
    new, songs, soon_to_go = await asyncio.to_thread(count_user_tracks, plex_user)
    recent_requests = get_recent_requests(plex_user, limit=3)
    
    # Get actual music directory for display (not DATA_DIR)
    user_folder = USER_MAPPING.get(plex_user)
    if not user_folder and plex_user in USER_MAPPING.values():
        user_folder = plex_user
    
    # For unified libraries, use MUSIC_BASE_DIR directly
    if user_folder:
        music_library_path = os.path.join(MUSIC_BASE_DIR, user_folder)
    else:
        music_library_path = MUSIC_BASE_DIR

    logger.info(f"📊 Library status retrieved for user '{plex_user}': {songs} songs, {new} new, {soon_to_go} soon to go")

    embed = discord.Embed(title=f"📊 {plex_user.capitalize()}'s Library Status", color=discord.Color.blue())
    embed.add_field(name="🆕 On probation", value=str(new), inline=True)
    embed.add_field(name="⏳ Soon to go", value=str(soon_to_go), inline=True)
    embed.add_field(name="🎵 Total Tracks", value=str(songs), inline=False)
    
    if recent_requests:
        requests_list = "\n".join([f"  • {req['artist']} - {req['title']}" for req in recent_requests[-3:]])
        embed.add_field(name="📝 Recent Requests", value=requests_list, inline=False)
    
    embed.set_footer(text=f"Library Path: {music_library_path or 'Not Found'}")
    await interaction.followup.send(embed=embed, ephemeral=True)
    # The counts are the files themselves; Plex catches up in the background.
    asyncio.create_task(refresh_plex_library(plex_user))


def _cleanup_summary(log_file: str) -> List[str]:
    """The counts of the merger's closing line ("AlbumArtistMerger completed in
    12.0s — artist normalisations: 22, album dir merges: 0, …"), the ones
    that did something."""
    try:
        with open(log_file, errors='replace') as fh:
            last = [line for line in fh if 'AlbumArtistMerger completed in' in line][-1]
    except (OSError, IndexError):
        return []
    counts = [part.strip() for part in last.split('—', 1)[-1].split(',')]
    return [c for c in counts if not c.endswith(': 0')] or ["nothing to do"]


async def _run_clean_library(interaction: discord.Interaction, preview: bool) -> None:
    """Admin only: tidy the shared library in the background
    (album_artist_merger.py, every pass) and report in the admin's private
    thread. A preview only reports what would change. One cleanup runs at a
    time; song requests wait while it does."""
    global CLEANUP_RUNNING, CLEANUP_OWNER
    if not _in_requests_channel(interaction):
        await interaction.response.send_message("❌ Use this command in the music requests channel.", ephemeral=True)
        return
    if not _is_admin(interaction):
        await interaction.response.send_message("❌ Only the admin can clean up the shared library.", ephemeral=True)
        return
    if CLEANUP_RUNNING:
        await interaction.response.send_message(
            f"❌ A library cleanup is already running for **{CLEANUP_OWNER}**. Please try again later.", ephemeral=True)
        return
    CLEANUP_RUNNING, CLEANUP_OWNER = True, interaction.user.name
    await interaction.response.defer(ephemeral=True)
    thread = await _request_thread(interaction.channel, interaction.user)
    reply = _ThreadReply(thread) if thread is not None else None
    title = "🧹 Library cleanup" + (" preview" if preview else "")
    log_file = os.path.join(DATA_DIR, 'library_cleanup.log')
    logger.info(f"{title} started by {interaction.user.name}")
    try:
        started = discord.Embed(
            title=f"{title} started", color=discord.Color.orange(),
            description=("Nothing is changed: this lists what a cleanup would do. " if preview else "")
                        + "One folder per artist and per album (Lidarr's names win; Lidarr moves its own files), "
                          "loose files filed, albums matched to Lidarr's, duplicate songs (same recording by "
                          "sound) moved to the quarantine folder, Plex's split albums joined."
                        + ("" if preview else " Song requests wait until it is done."))
        status = await reply.send(embed=started) if reply else _NoMessage()
        await interaction.followup.send(f"🧹 Started — follow it in {thread.mention}." if thread else "🧹 Started.",
                                        ephemeral=True)
        cmd = ['python3', '/app/album_artist_merger.py', '--pass', 'all'] + (['--dry-run'] if preview else [])
        with open(log_file, 'wb') as log:
            proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, close_fds=True, env=os.environ.copy())
            await asyncio.get_event_loop().run_in_executor(None, proc.wait)
        summary = _cleanup_summary(log_file)
        ok = proc.returncode == 0
        done = discord.Embed(title=f"{title} finished" + ("" if ok else " with errors"),
                             color=discord.Color.green() if ok else discord.Color.red(),
                             timestamp=discord.utils.utcnow())
        done.add_field(name="📊 Would do" if preview else "📊 Done", inline=False,
                       value="\n".join(f"• {line}" for line in summary[:10]) or "No summary in the log.")
        done.add_field(name="📝 Log", value=f"`{log_file}`", inline=False)
        try:
            await status.edit(embed=done)
        except Exception:
            if reply:
                await reply.send(embed=done)
    except Exception as e:
        logger.error(f"❌ Library cleanup failed: {e}", exc_info=True)
        if reply:
            await reply.send(embed=discord.Embed(title=f"{title} failed", description=str(e)[:1000],
                                                 color=discord.Color.red()))
    finally:
        CLEANUP_RUNNING, CLEANUP_OWNER = False, None
        async with PENDING_REJECTION_LOCK:
            for message in list(PENDING_REJECTION_MESSAGES):
                try:
                    await message.delete()
                except Exception:
                    pass
            PENDING_REJECTION_MESSAGES.clear()


def _is_admin(interaction: discord.Interaction) -> bool:
    """The configured admin, or the server's owner: Discord shows the owner
    every command, and a command they can see should not refuse them."""
    guild = interaction.guild
    if guild is None:
        return False
    if getattr(guild, 'owner_id', None) == interaction.user.id:
        return True
    admin = _admin_member(guild)
    return admin is not None and admin.id == interaction.user.id


@bot.tree.command(name="one_star_delete", description="Admin: whether rating a song one star in Plex deletes it")
@app_commands.guild_only()
@app_commands.default_permissions(manage_guild=True)   # hidden from members without Manage Server
@app_commands.describe(state="on: songs you rate one star from now on are deleted; off: none are. Empty: show the setting")
@app_commands.choices(state=[app_commands.Choice(name="on", value="on"),
                             app_commands.Choice(name="off", value="off")])
async def one_star_delete(interaction: discord.Interaction, state: Optional[app_commands.Choice[str]] = None):
    """The admin turns one-star deletion on or off (runtime_settings
    ONE_STAR_DELETE): the one-star watcher checks it before every pass.
    Switching it on keeps the time (ONE_STAR_DELETE_SINCE): only one-star
    ratings given from then on delete a song, never those given while it was
    off. Without a state, the current setting is shown."""
    import runtime_settings
    if not _in_requests_channel(interaction):
        await interaction.response.send_message("❌ Use this command in the music requests channel.", ephemeral=True)
        return
    if not _is_admin(interaction):
        await interaction.response.send_message("❌ Only the admin can change this.", ephemeral=True)
        return
    since = runtime_settings.get_value('ONE_STAR_DELETE_SINCE')
    if not isinstance(since, (int, float)) or isinstance(since, bool):
        since = None
    if state is not None:
        turn_on = state.value == 'on'
        if not turn_on:
            since = None
        elif since is None or not runtime_settings.one_star_delete():
            since = time.time()
        runtime_settings.update({'ONE_STAR_DELETE': turn_on, 'ONE_STAR_DELETE_SINCE': since})
        logger.info(f"⭐ One-star deletion turned {state.value} by {interaction.user.name}")
    if runtime_settings.one_star_delete():
        counted = f"since <t:{int(since)}:f>" if since else "from now on"
        text = (f"⭐ One-star deletion is **on**: a song you rate exactly one star in Plex {counted} is deleted within a "
                "minute, for everyone. Songs you rated one star before that are kept; to delete one, clear its "
                "rating and rate it one star again. Nothing is blacklisted, so it can be requested or downloaded again.")
    else:
        text = ("⭐ One-star deletion is **off**: your one-star ratings delete nothing, now or when it is switched "
                "back on (only ratings given after that count). A song two users rate one star is still first to "
                "go when disk space runs low.")
    await interaction.response.send_message(text, ephemeral=True)


@bot.tree.command(name="clean_library", description="Admin: tidy the library (artists, albums, duplicates, Lidarr)")
@app_commands.guild_only()
@app_commands.default_permissions(manage_guild=True)   # hidden from members without Manage Server
@app_commands.describe(preview="True: only list what would change")
async def clean_library(interaction: discord.Interaction, preview: bool = False):
    await _run_clean_library(interaction, preview=preview)


async def main():
    """Run the Discord bot with improved DNS error handling."""
    if not DISCORD_BOT_TOKEN:
        logger.error("❌ DISCORD_BOT_TOKEN not set in environment!")
        return
    
    logger.info("🤖 Starting Music AI Discord Bot...")
    logger.info(f"🧩 Process role: {PROCESS_ROLE}")
    logger.info(f"🎮 APP_USER_NAME: {os.getenv('APP_USER_NAME', '')}")
    logger.info(f"🎵 Music base directory: {MUSIC_BASE_DIR}")
    logger.info(f"💾 Data directory: {DATA_DIR}")
    logger.info(f"📂 Request database: {REQUESTS_DB}")
    load_request_history()
    
    # The VPN comes up with the container, so the first logins can fail on
    # DNS; keep trying (backoff capped at a minute) until Discord answers.
    retry_count = 0
    while True:
        try:
            logger.info("🔗 Connecting to Discord...")
            async with bot:
                await bot.start(DISCORD_BOT_TOKEN)
            break
        except discord.errors.LoginFailure:
            logger.error("❌ Failed to login with Discord token. Check DISCORD_BOT_TOKEN.")
            break
        except (OSError, aiohttp.ClientConnectorDNSError, socket.gaierror) as e:
            retry_count += 1
            wait_time = min(2 ** retry_count, 60)
            logger.warning(f"⚠️ Network error (attempt {retry_count}): {type(e).__name__}")
            logger.info(f"🔄 Retrying in {wait_time}s...")
            await asyncio.sleep(wait_time)
            # Leaving `async with bot` closed its HTTP connector; a retry on
            # it fails with "Session is closed" — the bot needs a fresh one.
            bot.http.connector = discord.utils.MISSING
            bot.clear()
        except Exception as e:
            logger.error(f"❌ Discord bot error: {e}", exc_info=True)
            break

def notify_discord_error(error_message: str, delete_after: int = 300):
    """
    Queue an error message to Discord for asynchronous sending.
    This is a synchronous wrapper around send_error_to_discord for use in non-async contexts.
    Writes to a JSON line file that is processed by the background check_arl_and_notifications task.
    
    Args:
        error_message: Error text to send
        delete_after: Seconds after which to delete the message (0 to keep indefinitely; default 300s = 5 minutes)
    """
    try:
        # Queue the error in the notifications file
        entry = {
            'type': 'error',
            'message': error_message,
            'delete_after': delete_after,
            'timestamp': datetime.now().isoformat()
        }
        # Append to notification file (creating if necessary)
        _notif_file = os.path.join(DATA_DIR, 'discord_notifications.jsonl')
        os.makedirs(os.path.dirname(_notif_file), exist_ok=True)
        with open(_notif_file, 'a') as f:
            f.write(json.dumps(entry) + '\n')
        logger.debug(f"Queued Discord error notification (will auto-delete after {delete_after}s)")
    except Exception as e:
        logger.debug(f"Could not queue Discord error notification: {e}")

if __name__ == '__main__':
    import metadata_proxy
    metadata_proxy.install()          # lookups outside the VPN, downloads in it

    logger.info("=" * 60)
    logger.info("🎵 Music AI Discord Bot - Initialization")
    logger.info("=" * 60)
    asyncio.run(main())
