import asyncio
import discord
from discord.ext import commands, tasks
from discord import app_commands
import aiohttp
from bs4 import BeautifulSoup
import re
import os
import io
import json
import unicodedata
from dotenv import load_dotenv
from datetime import datetime, timezone

load_dotenv()

# ═══════════════════════════════════════════════════════════════
#  CONFIG
# ═══════════════════════════════════════════════════════════════
TOKEN             = os.getenv("DISCORD_TOKEN")
CHANNEL_UPDATE_ID = int(os.getenv("DISCORD_CHANNEL_ID", 0))
PREFIX            = "."
PLACE_ID          = "109983668079237"
CHECK_MINUTES     = 5

# ⚠️  Mets ici ton ID Discord (clic droit sur ton profil → Copier l'identifiant)
OWNER_ID = int(os.getenv("OWNER_ID", 0))

# ── Fichier de sauvegarde ─────────────────────────────────────
CONFIG_FILE = "bot_config.json"

def _load_config() -> dict:
    """Charge la config depuis le fichier JSON."""
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}

def _save_config(data: dict):
    """Sauvegarde la config dans le fichier JSON."""
    try:
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
    except Exception as e:
        print(f"[CONFIG] Erreur sauvegarde : {e}")

def _get(key: str, default=None):
    d = _load_config()
    return d.get(key, default)

def _set(key: str, value):
    d = _load_config()
    d[key] = value
    _save_config(d)

def _del(key: str, subkey: str):
    d = _load_config()
    if key in d and str(subkey) in d[key]:
        del d[key][str(subkey)]
        _save_config(d)

# ── Logs config ──────────────────────────────────────────────
# guild_id → channel_id du salon de logs
logs_config: dict[int, int] = {}

async def send_log(guild: discord.Guild, embed: discord.Embed):
    """Envoie un embed dans le salon de logs configuré."""
    ch_id = logs_config.get(guild.id)
    if not ch_id:
        return
    ch = guild.get_channel(ch_id)
    if ch:
        try:
            await ch.send(embed=embed)
        except Exception:
            pass

def format_staff(author: discord.Member) -> str:
    """Formate le pseudo complet du staff pour les logs."""
    display  = author.display_name
    username = str(author)
    uid      = author.id
    mention  = author.mention
    if display != author.name:
        return f"{mention}\n**{display}** (`{username}` · `{uid}`)"
    else:
        return f"{mention}\n**{username}** · `{uid}`"

VALUES_URL = "https://moonvalues.com/moonvalues/Games/SAB/stealabrainrot-value-list.html"
HEADERS    = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "fr-FR,fr;q=0.9,en;q=0.8",
}

# ── État global ──────────────────────────────────────────────
last_game_updated = None

# autorole_config est maintenant persistant via bot_config.json
# Helpers pour y accéder proprement
def autorole_get(guild_id: int):
    d = _get("autorole", {})
    return d.get(str(guild_id))

def autorole_set(guild_id: int, role_id: int):
    d = _get("autorole", {})
    d[str(guild_id)] = role_id
    _set("autorole", d)

def autorole_del(guild_id: int):
    _del("autorole", guild_id)

# ── Config welcome / au revoir ───────────────────────────────
# Clés JSON : "welcome" et "goodbye"
# Structure par guild_id : {channel_id, message, enabled}
# Variables disponibles dans le message :
#   {mention}  → mention du membre
#   {username} → pseudo Discord (sans tag)
#   {tag}      → pseudo#discriminateur
#   {server}   → nom du serveur
#   {count}    → nombre de membres actuel

DEFAULT_WELCOME_MSG = "👋 Bienvenue {mention} sur **{server}** ! Tu es notre **{count}ème** membre 🎉"
DEFAULT_GOODBYE_MSG = "😢 **{username}** a quitté le serveur. On était **{count}** membres."

def _wg_get(key: str, guild_id: int) -> dict:
    d = _get(key, {})
    return d.get(str(guild_id), {})

def _wg_set(key: str, guild_id: int, data: dict):
    d = _get(key, {})
    d[str(guild_id)] = data
    _set(key, d)

def welcome_get(guild_id: int) -> dict:
    return _wg_get("welcome", guild_id)

def welcome_set(guild_id: int, **kwargs):
    current = welcome_get(guild_id)
    current.update(kwargs)
    _wg_set("welcome", guild_id, current)

def goodbye_get(guild_id: int) -> dict:
    return _wg_get("goodbye", guild_id)

def goodbye_set(guild_id: int, **kwargs):
    current = goodbye_get(guild_id)
    current.update(kwargs)
    _wg_set("goodbye", guild_id, current)

def format_wg_message(template: str, member: discord.Member) -> str:
    return template.replace("{mention}", member.mention) \
                   .replace("{username}", member.display_name) \
                   .replace("{tag}", str(member)) \
                   .replace("{server}", member.guild.name) \
                   .replace("{count}", str(member.guild.member_count))

# ── Config tickets par serveur ───────────────────────────────
# guild_id → {category_id, logs_id, support_role_id, panel_msg_id}
ticket_config:  dict[int, dict] = {}
# channel_id → {user_id, guild_id, claimed_by, priority, created_at, number}
active_tickets: dict[int, dict] = {}
# guild_id → compteur de tickets
ticket_counter: dict[int, int]  = {}

# ── Cache des invitations ─────────────────────────────────────
# guild_id → {code → uses}
invite_cache: dict[int, dict[str, int]] = {}
# guild_id → {inviter_id → {"invites": int, "left": int, "members": [member_id]}}
invite_stats: dict[int, dict[int, dict]] = {}
# guild_id → channel_id du salon de logs invitations dédié
invite_logs_config: dict[int, int] = {}

# ═══════════════════════════════════════════════════════════════
#  BOT SETUP
# ═══════════════════════════════════════════════════════════════
intents = discord.Intents.default()
intents.message_content = True
intents.members         = True

bot = commands.Bot(command_prefix=PREFIX, intents=intents, help_command=None)

# ═══════════════════════════════════════════════════════════════
#  ROBLOX API
# ═══════════════════════════════════════════════════════════════
async def get_universe_id(session: aiohttp.ClientSession) -> int:
    url = f"https://apis.roblox.com/universes/v1/places/{PLACE_ID}/universe"
    async with session.get(url) as r:
        return (await r.json())["universeId"]

async def get_game_info(session: aiohttp.ClientSession, uid: int) -> dict:
    url = f"https://games.roblox.com/v1/games?universeIds={uid}"
    async with session.get(url) as r:
        return (await r.json())["data"][0]

async def get_update_log(session: aiohttp.ClientSession) -> list[dict]:
    url = f"https://games.roblox.com/v1/games/{await get_universe_id(session)}/updates"
    try:
        async with session.get(url) as r:
            if r.status == 200:
                return (await r.json()).get("data", [])[:3]
    except Exception:
        pass
    return []

# ═══════════════════════════════════════════════════════════════
#  SCRAPER — VALEURS RÉELLES (MoonValues)
# ═══════════════════════════════════════════════════════════════
async def scrape_trade_values(session: aiohttp.ClientSession) -> list[dict]:
    async with session.get(VALUES_URL, headers=HEADERS) as r:
        if r.status != 200:
            raise ConnectionError(f"MoonValues indisponible (HTTP {r.status})")
        html = await r.text()

    soup  = BeautifulSoup(html, "html.parser")
    items = []
    for h4 in soup.find_all("h4"):
        name = h4.get_text(strip=True)
        if not name:
            continue
        block_text = ""
        for sib in h4.next_siblings:
            if sib.name == "h4":
                break
            if hasattr(sib, "get_text"):
                block_text += sib.get_text(separator="\n") + "\n"
            elif isinstance(sib, str):
                block_text += sib + "\n"

        def extract(label: str) -> str:
            m = re.search(rf"{label}:\s*([^\n]+)", block_text, re.IGNORECASE)
            return m.group(1).strip() if m else "N/A"

        items.append({
            "name":       name,
            "normal":     extract("Normal.*?Value"),
            "rainbow":    extract("Rainbow.*?Value"),
            "demand":     extract("Demand"),
            "date_added": extract("Date Added"),
        })
    return items

def demand_to_tier(demand: str) -> str:
    d = demand.lower()
    if "very high" in d or "extreme" in d: return "S"
    if "high" in d:                        return "A"
    if "medium" in d or "moderate" in d:   return "B"
    return "C"

def demand_emoji(tier: str) -> str:
    return {"S": "🔥", "A": "⭐", "B": "🔵", "C": "⚪"}.get(tier, "⚪")

# ═══════════════════════════════════════════════════════════════
#  EMBEDS UTILITAIRES
# ═══════════════════════════════════════════════════════════════
TIER_COLORS = {"S": 0xFFD700, "A": 0xFF6B35, "B": 0x9B59B6, "C": 0x3498DB}

def embed_trade(items: list[dict], last_update: str) -> list[discord.Embed]:
    tiers: dict[str, list] = {"S": [], "A": [], "B": [], "C": []}
    for item in items:
        tiers[demand_to_tier(item["demand"])].append(item)
    embeds = []
    header = discord.Embed(
        title="📊  Steal a Brainrot — Tier List de Trade",
        description=(
            f"Source : **MoonValues** • Mis à jour : **{last_update}**\n"
            "Valeurs en **$/s in-game** • Données réelles"
        ),
        color=0xFFD700, timestamp=datetime.now(timezone.utc)
    )
    header.set_footer(text="moonvalues.com • SAB Bot")
    embeds.append(header)
    for tier_name, tier_items in tiers.items():
        if not tier_items:
            continue
        lines = []
        for it in tier_items[:15]:
            rb = f" *(Rainbow: {it['rainbow']})*" if it["rainbow"] != "N/A" else ""
            lines.append(
                f"**{it['name']}** — {it['normal']}{rb}\n"
                f"  ↳ Demande : `{it['demand']}` | Ajouté : `{it['date_added']}`"
            )
        e = discord.Embed(
            title=f"{demand_emoji(tier_name)}  Tier {tier_name}",
            description="\n".join(lines)[:4096],
            color=TIER_COLORS[tier_name],
        )
        embeds.append(e)
    return embeds

def embed_update(game_info: dict, updates: list[dict]) -> discord.Embed:
    e = discord.Embed(
        title="🆕  Steal a Brainrot — Nouvelle Update !",
        url=f"https://www.roblox.com/games/{PLACE_ID}",
        color=0xFF4500, timestamp=datetime.now(timezone.utc)
    )
    e.add_field(name="🎮 Jeu",             value=game_info.get("name", "SAB"), inline=True)
    e.add_field(name="👥 Joueurs en ligne", value=f"{game_info.get('playing', 0):,}", inline=True)
    e.add_field(name="🎯 Visites totales",  value=f"{game_info.get('visits', 0):,}",  inline=True)
    if updates:
        body = updates[0].get("body", "Aucun détail disponible.")[:500]
        e.add_field(name="📋 Notes de patch", value=body, inline=False)
    e.set_footer(text="Source : API Roblox officielle")
    return e

def embed_error(msg: str) -> discord.Embed:
    return discord.Embed(description=f"❌ {msg}", color=0xFF0000)

def embed_success(msg: str) -> discord.Embed:
    return discord.Embed(description=f"✅ {msg}", color=0x00FF88)

# ═══════════════════════════════════════════════════════════════
#  WATCHER D'UPDATES
# ═══════════════════════════════════════════════════════════════
@tasks.loop(minutes=CHECK_MINUTES)
async def check_for_update():
    global last_game_updated
    channel = bot.get_channel(CHANNEL_UPDATE_ID)
    if not channel:
        return
    try:
        async with aiohttp.ClientSession() as s:
            uid       = await get_universe_id(s)
            game_info = await get_game_info(s, uid)
            updated   = game_info.get("updated")
        if updated and last_game_updated and updated != last_game_updated:
            async with aiohttp.ClientSession() as s:
                logs = await get_update_log(s)
            await channel.send(embed=embed_update(game_info, logs))
        last_game_updated = updated
    except Exception as e:
        print(f"[WATCHER] Erreur : {e}")

@check_for_update.before_loop
async def before_check():
    await bot.wait_until_ready()

# ═══════════════════════════════════════════════════════════════
#  SYSTÈME DE TICKETS — HELPERS
# ═══════════════════════════════════════════════════════════════
PRIORITY_COLORS = {
    "low":    (0x57F289, "🟢 Faible"),
    "medium": (0xFEE75C, "🟡 Moyenne"),
    "high":   (0xED4245, "🔴 Haute"),
}

async def generate_transcript(channel: discord.TextChannel) -> io.BytesIO:
    """Génère un fichier texte avec l'historique du ticket."""
    lines = [
        f"═══════════════════════════════════════════\n"
        f"  TRANSCRIPT — {channel.name}\n"
        f"  Serveur : {channel.guild.name}\n"
        f"  Exporté le : {datetime.now(timezone.utc).strftime('%d/%m/%Y à %H:%M')} UTC\n"
        f"═══════════════════════════════════════════\n\n"
    ]
    async for msg in channel.history(limit=500, oldest_first=True):
        ts   = msg.created_at.strftime("%d/%m/%Y %H:%M")
        name = str(msg.author)
        content = msg.content or ""
        if msg.embeds:
            for emb in msg.embeds:
                title = emb.title or ""
                desc  = emb.description or ""
                content += f"\n[EMBED] {title} — {desc[:200]}"
        if msg.attachments:
            content += "\n[PIÈCE JOINTE] " + ", ".join(a.filename for a in msg.attachments)
        lines.append(f"[{ts}] {name}: {content}\n")
    buf = io.BytesIO("\n".join(lines).encode("utf-8"))
    buf.seek(0)
    return buf

async def send_transcript_to_logs(guild: discord.Guild, ticket_info: dict,
                                   channel: discord.TextChannel, closer: discord.Member):
    """Envoie le transcript dans le salon logs."""
    cfg     = ticket_config.get(guild.id, {})
    logs_id = cfg.get("logs_id")
    if not logs_id:
        return
    logs_ch = guild.get_channel(logs_id)
    if not logs_ch:
        return

    user = guild.get_member(ticket_info.get("user_id"))
    claimed = guild.get_member(ticket_info.get("claimed_by")) if ticket_info.get("claimed_by") else None
    priority = ticket_info.get("priority", "low")
    p_color, p_label = PRIORITY_COLORS.get(priority, PRIORITY_COLORS["low"])

    e = discord.Embed(
        title=f"📋  Ticket #{ticket_info.get('number', '?')} fermé",
        color=p_color,
        timestamp=datetime.now(timezone.utc)
    )
    e.add_field(name="👤 Ouvert par",   value=user.mention if user else "Inconnu",       inline=True)
    e.add_field(name="🔒 Fermé par",    value=closer.mention,                             inline=True)
    e.add_field(name="⚡ Priorité",     value=p_label,                                    inline=True)
    e.add_field(name="✋ Pris en charge",value=claimed.mention if claimed else "Personne",inline=True)
    e.add_field(name="📅 Ouvert le",
                value=ticket_info.get("created_at", "?"),                                 inline=True)
    e.add_field(name="🏷️ Canal",        value=f"`{channel.name}`",                        inline=True)
    e.set_footer(text=f"Serveur : {guild.name}")

    buf  = await generate_transcript(channel)
    file = discord.File(buf, filename=f"ticket-{ticket_info.get('number','0')}-transcript.txt")
    await logs_ch.send(embed=e, file=file)

def build_ticket_embed(user: discord.Member, ticket_number: int,
                        priority: str = "low") -> discord.Embed:
    """Embed affiché à l'ouverture d'un ticket."""
    p_color, p_label = PRIORITY_COLORS.get(priority, PRIORITY_COLORS["low"])
    e = discord.Embed(
        title=f"🎫  Ticket #{ticket_number:04d}",
        description=(
            f"Bienvenue {user.mention} !\n\n"
            "Décris ton problème ou ta demande ci-dessous.\n"
            "Le staff va te répondre dès que possible.\n\n"
            "━━━━━━━━━━━━━━━━━━━━━━━"
        ),
        color=p_color,
        timestamp=datetime.now(timezone.utc)
    )
    e.add_field(name="👤 Membre",    value=user.mention,                      inline=True)
    e.add_field(name="⚡ Priorité",  value=p_label,                            inline=True)
    e.add_field(name="✋ Pris en charge", value="En attente...",               inline=True)
    e.set_thumbnail(url=user.display_avatar.url)
    e.set_footer(text="Utilise les boutons ci-dessous pour gérer ce ticket")
    return e

# ═══════════════════════════════════════════════════════════════
#  SYSTÈME DE TICKETS — VIEWS (BOUTONS)
# ═══════════════════════════════════════════════════════════════

# ── Vue : Confirmation de fermeture ─────────────────────────
class TicketCloseConfirmView(discord.ui.View):
    def __init__(self, closer: discord.Member):
        super().__init__(timeout=30)
        self.closer  = closer
        self.result  = None

    @discord.ui.button(label="Confirmer la fermeture", style=discord.ButtonStyle.danger,
                        emoji="🔒", custom_id="tkt_confirm_close")
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user != self.closer:
            return await interaction.response.send_message(
                "Seul celui qui a initié la fermeture peut confirmer.", ephemeral=True
            )
        self.result = True
        self.stop()
        await interaction.response.defer()

    @discord.ui.button(label="Annuler", style=discord.ButtonStyle.secondary,
                        emoji="✖️", custom_id="tkt_cancel_close")
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.result = False
        self.stop()
        await interaction.response.send_message("❌ Fermeture annulée.", ephemeral=True)

# ── Vue : Contrôles du ticket (dans le channel) ──────────────
class TicketControlView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    # ── Fermer le ticket ──
    @discord.ui.button(label="Fermer", style=discord.ButtonStyle.danger,
                        emoji="🔒", row=0, custom_id="persistent:tkt_close")
    async def close_ticket(self, interaction: discord.Interaction, button: discord.ui.Button):
        channel = interaction.channel
        if channel.id not in active_tickets:
            return await interaction.response.send_message(
                "Ce canal n'est pas un ticket actif.", ephemeral=True
            )
        ticket_info = active_tickets[channel.id]
        cfg         = ticket_config.get(interaction.guild.id, {})
        support_rid = cfg.get("support_role_id")
        is_support  = (
            interaction.user.guild_permissions.manage_channels
            or (support_rid and any(r.id == support_rid for r in interaction.user.roles))
            or interaction.user.id == ticket_info["user_id"]
        )
        if not is_support:
            return await interaction.response.send_message(
                "Tu n'as pas la permission de fermer ce ticket.", ephemeral=True
            )

        confirm_view = TicketCloseConfirmView(interaction.user)
        e = discord.Embed(
            title="⚠️  Fermer ce ticket ?",
            description=(
                "Le ticket va être **fermé et supprimé**.\n"
                "Un transcript sera sauvegardé dans les logs.\n\n"
                "Confirme dans les **30 secondes**."
            ),
            color=0xFF4500
        )
        await interaction.response.send_message(embed=e, view=confirm_view, ephemeral=False)
        await confirm_view.wait()

        if not confirm_view.result:
            return

        await interaction.channel.send(embed=discord.Embed(
            description="🔒 Fermeture du ticket en cours...", color=0xFF4500
        ))

        await send_transcript_to_logs(interaction.guild, ticket_info, channel, interaction.user)
        del active_tickets[channel.id]
        await channel.delete(reason=f"Ticket fermé par {interaction.user}")

    # ── Claim / Unclaim ──
    @discord.ui.button(label="Prendre en charge", style=discord.ButtonStyle.success,
                        emoji="✋", row=0, custom_id="persistent:tkt_claim")
    async def claim_ticket(self, interaction: discord.Interaction, button: discord.ui.Button):
        channel = interaction.channel
        if channel.id not in active_tickets:
            return await interaction.response.send_message(
                "Ce canal n'est pas un ticket actif.", ephemeral=True
            )
        ticket_info = active_tickets[channel.id]
        cfg         = ticket_config.get(interaction.guild.id, {})
        support_rid = cfg.get("support_role_id")
        is_support  = (
            interaction.user.guild_permissions.manage_channels
            or (support_rid and any(r.id == support_rid for r in interaction.user.roles))
        )
        if not is_support:
            return await interaction.response.send_message(
                "Seul le staff peut prendre en charge un ticket.", ephemeral=True
            )

        already_claimed = ticket_info.get("claimed_by")
        if already_claimed and already_claimed != interaction.user.id:
            claimer = interaction.guild.get_member(already_claimed)
            name    = claimer.mention if claimer else "quelqu'un"
            return await interaction.response.send_message(
                f"Ce ticket est déjà pris en charge par {name}.", ephemeral=True
            )

        if already_claimed == interaction.user.id:
            ticket_info["claimed_by"] = None
            button.label = "Prendre en charge"
            button.style = discord.ButtonStyle.success
            await interaction.response.edit_message(view=self)
            await interaction.followup.send(embed=discord.Embed(
                description=f"✋ {interaction.user.mention} a libéré ce ticket.",
                color=0xFEE75C
            ))
        else:
            ticket_info["claimed_by"] = interaction.user.id
            button.label = "Libérer"
            button.style = discord.ButtonStyle.secondary
            await interaction.response.edit_message(view=self)
            await interaction.followup.send(embed=discord.Embed(
                description=f"✋ {interaction.user.mention} prend en charge ce ticket !",
                color=0x57F289
            ))

    # ── Priorité ──
    @discord.ui.button(label="Priorité", style=discord.ButtonStyle.secondary,
                        emoji="⚡", row=0, custom_id="persistent:tkt_priority")
    async def set_priority(self, interaction: discord.Interaction, button: discord.ui.Button):
        channel = interaction.channel
        if channel.id not in active_tickets:
            return await interaction.response.send_message("Pas un ticket actif.", ephemeral=True)
        cfg         = ticket_config.get(interaction.guild.id, {})
        support_rid = cfg.get("support_role_id")
        is_support  = (
            interaction.user.guild_permissions.manage_channels
            or (support_rid and any(r.id == support_rid for r in interaction.user.roles))
        )
        if not is_support:
            return await interaction.response.send_message(
                "Seul le staff peut changer la priorité.", ephemeral=True
            )
        await interaction.response.send_message(
            embed=discord.Embed(
                description=(
                    "Choisis la priorité avec les commandes :\n"
                    "`.ticket priority low` 🟢\n"
                    "`.ticket priority medium` 🟡\n"
                    "`.ticket priority high` 🔴"
                ),
                color=0x5865F2
            ),
            ephemeral=True
        )

    # ── Ajouter un membre ──
    @discord.ui.button(label="Ajouter membre", style=discord.ButtonStyle.secondary,
                        emoji="➕", row=1, custom_id="persistent:tkt_add")
    async def add_member(self, interaction: discord.Interaction, button: discord.ui.Button):
        cfg         = ticket_config.get(interaction.guild.id, {})
        support_rid = cfg.get("support_role_id")
        is_support  = (
            interaction.user.guild_permissions.manage_channels
            or (support_rid and any(r.id == support_rid for r in interaction.user.roles))
        )
        if not is_support:
            return await interaction.response.send_message(
                "Seul le staff peut ajouter des membres.", ephemeral=True
            )
        await interaction.response.send_message(
            embed=discord.Embed(
                description="Utilise `.ticket add @membre` pour ajouter quelqu'un.",
                color=0x5865F2
            ),
            ephemeral=True
        )

    # ── Retirer un membre ──
    @discord.ui.button(label="Retirer membre", style=discord.ButtonStyle.secondary,
                        emoji="➖", row=1, custom_id="persistent:tkt_remove")
    async def remove_member(self, interaction: discord.Interaction, button: discord.ui.Button):
        cfg         = ticket_config.get(interaction.guild.id, {})
        support_rid = cfg.get("support_role_id")
        is_support  = (
            interaction.user.guild_permissions.manage_channels
            or (support_rid and any(r.id == support_rid for r in interaction.user.roles))
        )
        if not is_support:
            return await interaction.response.send_message(
                "Seul le staff peut retirer des membres.", ephemeral=True
            )
        await interaction.response.send_message(
            embed=discord.Embed(
                description="Utilise `.ticket remove @membre` pour retirer quelqu'un.",
                color=0x5865F2
            ),
            ephemeral=True
        )

    # ── Transcript ──
    @discord.ui.button(label="Transcript", style=discord.ButtonStyle.secondary,
                        emoji="📄", row=1, custom_id="persistent:tkt_transcript")
    async def get_transcript(self, interaction: discord.Interaction, button: discord.ui.Button):
        cfg         = ticket_config.get(interaction.guild.id, {})
        support_rid = cfg.get("support_role_id")
        is_support  = (
            interaction.user.guild_permissions.manage_channels
            or (support_rid and any(r.id == support_rid for r in interaction.user.roles))
        )
        if not is_support:
            return await interaction.response.send_message(
                "Seul le staff peut exporter le transcript.", ephemeral=True
            )
        await interaction.response.defer(ephemeral=True)
        buf  = await generate_transcript(interaction.channel)
        num  = active_tickets.get(interaction.channel.id, {}).get("number", 0)
        file = discord.File(buf, filename=f"transcript-ticket-{num:04d}.txt")
        await interaction.followup.send(
            content="📄 Transcript généré :", file=file, ephemeral=True
        )

# ── Vue : Panneau d'ouverture de ticket ──────────────────────
class TicketPanelView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Ouvrir un ticket", style=discord.ButtonStyle.primary,
                        emoji="🎫", custom_id="persistent:tkt_open")
    async def open_ticket(self, interaction: discord.Interaction, button: discord.ui.Button):
        guild = interaction.guild
        user  = interaction.user
        cfg   = ticket_config.get(guild.id, {})

        # Vérif : ticket déjà ouvert par cet utilisateur
        for ch_id, info in active_tickets.items():
            if info["user_id"] == user.id and info["guild_id"] == guild.id:
                ch = guild.get_channel(ch_id)
                if ch:
                    return await interaction.response.send_message(
                        f"Tu as déjà un ticket ouvert : {ch.mention}", ephemeral=True
                    )

        # Catégorie
        cat_id = cfg.get("category_id")
        cat    = guild.get_channel(cat_id) if cat_id else None

        # Compteur
        ticket_counter[guild.id] = ticket_counter.get(guild.id, 0) + 1
        number = ticket_counter[guild.id]

        # Permissions du channel
        overwrites = {
            guild.default_role: discord.PermissionOverwrite(read_messages=False),
            user:               discord.PermissionOverwrite(
                read_messages=True, send_messages=True, attach_files=True, embed_links=True
            ),
            guild.me:           discord.PermissionOverwrite(
                read_messages=True, send_messages=True, manage_channels=True
            ),
        }

        # ── Ajoute TOUS les rôles staff détectés ─────────────────
        # Mots-clés staff (basés sur STAFF_HIERARCHY + CONF_PERMS_PRESETS)
        STAFF_KEYWORDS = [
            "fondateur", "owner", "co-fondateur", "cofondateur",
            "grand admin", "grand administrateur",
            "administrateur", "admin",
            "responsable staff", "resp staff",
            "développeur", "developpeur", "dev",
            "modérateur chef", "moderateur chef", "modo chef", "chef modo",
            "modérateur", "moderateur", "modo", "mod",
            "adjoint", "modo adjoint",
            "helper senior", "helper sr",
            "helper", "support",
            "stagiaire",
            "graphiste",
            "animateur", "anim",
            "maître du jeu", "maitre du jeu", "mdj",
            "validateur", "photographe",
        ]

        def _is_staff_role(role: discord.Role) -> bool:
            if role.is_default() or role.managed:
                return False
            name = unicodedata.normalize("NFD", role.name.lower())
            name = "".join(c for c in name if unicodedata.category(c) != "Mn")
            return any(kw in name for kw in STAFF_KEYWORDS)

        staff_overwrite = discord.PermissionOverwrite(
            read_messages=True, send_messages=True,
            attach_files=True, embed_links=True,
            manage_messages=True, read_message_history=True
        )

        for role in guild.roles:
            if _is_staff_role(role) and role not in overwrites:
                overwrites[role] = staff_overwrite

        # Ajoute aussi le rôle support spécifique si configuré (au cas où il n'a pas été détecté)
        support_rid = cfg.get("support_role_id")
        if support_rid:
            support_role = guild.get_role(support_rid)
            if support_role and support_role not in overwrites:
                overwrites[support_role] = staff_overwrite

        try:
            channel = await guild.create_text_channel(
                name=f"🎫・ticket-{number:04d}-{user.name[:12]}",
                category=cat,
                overwrites=overwrites,
                topic=f"Ticket #{number:04d} ouvert par {user} ({user.id})",
                reason=f"Ticket #{number:04d} ouvert par {user}"
            )
        except discord.Forbidden:
            return await interaction.response.send_message(
                "Je n'ai pas la permission de créer un salon.", ephemeral=True
            )

        # Enregistrement
        active_tickets[channel.id] = {
            "user_id":    user.id,
            "guild_id":   guild.id,
            "claimed_by": None,
            "priority":   "low",
            "created_at": datetime.now(timezone.utc).strftime("%d/%m/%Y à %H:%M"),
            "number":     number,
        }

        # Embed d'accueil + boutons de contrôle
        ticket_embed = build_ticket_embed(user, number, "low")
        control_view = TicketControlView()

        # Mention du rôle support
        support_mention = ""
        if support_rid:
            sr = guild.get_role(support_rid)
            if sr:
                support_mention = f"{sr.mention} "

        await channel.send(
            content=f"{support_mention}{user.mention}",
            embed=ticket_embed,
            view=control_view
        )
        await interaction.response.send_message(
            f"✅ Ton ticket a été créé : {channel.mention}", ephemeral=True
        )

# ═══════════════════════════════════════════════════════════════
#  TEMPLATES DE SERVEUR
# ═══════════════════════════════════════════════════════════════
SERVER_TEMPLATES = [
    {
        "id": "spacebotv2", "emoji": "🚀",
        "keywords": ["space bot", "spacebot", "space bot v2", "spacebotv2"],
        "name_hint": "🚀 Space Bot V2 — Serveur de vente",
        "description": "Serveur officiel Space Bot V2 — achat de licences, support, communauté",
        "roles": [
            # ── STAFF ──────────────────────────────────────────────
            {"name": "👑 Fondateur",          "color": discord.Color.from_rgb(145,  70, 255), "hoist": True},
            {"name": "⚡ Développeur",        "color": discord.Color.from_rgb( 88, 101, 242), "hoist": True},
            {"name": "🛡️ Modérateur",         "color": discord.Color.from_rgb( 60,  80, 220), "hoist": True},
            {"name": "🤝 Helper",             "color": discord.Color.from_rgb(  0, 180, 200), "hoist": True},
            # ── CLIENTS ────────────────────────────────────────────
            {"name": "💎 Client Premium",     "color": discord.Color.from_rgb(255, 215,   0), "hoist": True},
            {"name": "🔥 Client Pro",         "color": discord.Color.from_rgb(145,  70, 255), "hoist": True},
            {"name": "✅ Client Basic",       "color": discord.Color.from_rgb( 88, 101, 242), "hoist": True},
            # ── COMMUNAUTÉ ─────────────────────────────────────────
            {"name": "👀 Visiteur",           "color": discord.Color.greyple(),               "hoist": False},
            {"name": "🤖 Bot",               "color": discord.Color.from_rgb( 85,  85,  85), "hoist": False},
            {"name": "Muted",                 "color": discord.Color.dark_grey(),             "hoist": False},
        ],
        "structure": [
            # ── INFORMATIONS ───────────────────────────────────────
            ("🌌 ── SPACE BOT V2 ──", False, [
                ("🚀・accueil",             "text", "Bienvenue sur Space Bot V2 — Le bot Discord ultime"),
                ("📋・règles",              "text", "Règles du serveur"),
                ("📣・annonces",            "text", "Annonces importantes"),
                ("🆕・mises-à-jour",        "text", "Changelog et nouvelles fonctionnalités"),
                ("🗺️・roadmap",             "text", "Fonctionnalités à venir"),
            ]),
            # ── BOUTIQUE ───────────────────────────────────────────
            ("🛒 ── BOUTIQUE ──", False, [
                ("💎・nos-offres",          "text", "Voir toutes les formules et tarifs"),
                ("💳・commander",           "text", "Passer commande — paiement PayPal sécurisé"),
                ("✅・commandes-validées",  "text", "Confirmations de commandes"),
                ("⭐・avis-clients",        "text", "Témoignages et avis des acheteurs"),
            ]),
            # ── ESPACE CLIENT ──────────────────────────────────────
            ("👤 ── ESPACE CLIENT ──", False, [
                ("📖・guide-installation",  "text", "Guide d'installation du bot étape par étape"),
                ("🔑・activer-ma-licence",  "text", "Comment activer ta licence avec +activate"),
                ("❓・faq",                 "text", "Questions fréquentes"),
                ("🎫・support",             "text", "Ouvre un ticket pour toute demande"),
            ]),
            # ── COMMUNAUTÉ ─────────────────────────────────────────
            ("💬 ── COMMUNAUTÉ ──", False, [
                ("💬・général",             "text", "Discussion générale"),
                ("💡・suggestions",         "text", "Propose des idées pour améliorer le bot"),
                ("🐛・signaler-un-bug",     "text", "Signale un problème"),
                ("🎨・showcase",            "text", "Montre ton serveur avec le bot"),
                ("🎙️・vocal-général",       "voice", ""),
            ]),
            # ── TICKETS ────────────────────────────────────────────
            ("🎫 ── SUPPORT ──", False, [
                ("🎫・ouvrir-un-ticket",    "text", "Ouvre un ticket ici"),
            ]),
            # ── PREMIUM PRIVÉ ──────────────────────────────────────
            ("💎 ── PREMIUM ──", True, [
                ("💎・lounge-premium",      "text", "Salon réservé aux clients Premium"),
                ("🔥・offres-exclusives",   "text", "Offres et réductions exclusives Premium"),
                ("🎙️・vocal-premium",       "voice", ""),
            ]),
            # ── STAFF PRIVÉ ────────────────────────────────────────
            ("🛠️ ── STAFF ──", True, [
                ("💬・staff-général",       "text", "Discussion staff"),
                ("📋・commandes-en-cours",  "text", "Suivi des commandes clients"),
                ("🚨・signalements",        "text", "Signalements et abus"),
                ("📝・logs-modération",     "text", "Logs des actions de modération"),
                ("📋・logs-tickets",        "text", "Logs des tickets fermés"),
                ("🔑・logs-licences",       "text", "Historique des clés générées"),
                ("🎙️・vocal-staff",         "voice", ""),
            ]),
        ],
    },
    {
        "id": "fps", "emoji": "🎯",
        "keywords": ["fps","cs2","valorant","fortnite","cod","shooting","tir","esport","compétitif","competitive","gaming"],
        "name_hint": "🎯 Gaming FPS",
        "description": "Serveur compétitif FPS — classements, scrim, setups",
        "roles": [
            {"name": "👑 Owner",       "color": discord.Color.red(),        "hoist": True},
            {"name": "🛡️ Modérateur",  "color": discord.Color.blue(),       "hoist": True},
            {"name": "🔨 Modo Jr",     "color": discord.Color.from_rgb(80,100,200), "hoist": True},
            {"name": "🎖️ Pro Player",  "color": discord.Color.gold(),       "hoist": True},
            {"name": "🔫 Joueur",      "color": discord.Color.green(),      "hoist": True},
            {"name": "👀 Spectateur",  "color": discord.Color.greyple(),    "hoist": False},
            {"name": "🤖 Bot",         "color": discord.Color.from_rgb(85,85,85), "hoist": False},
            {"name": "Muted",          "color": discord.Color.dark_grey(),  "hoist": False},
        ],
        "structure": [
            ("📢 INFORMATIONS", False, [("📌・règles","text","Règles"),("📣・annonces","text","Annonces"),("🔗・liens-utiles","text","Liens")]),
            ("💬 GÉNÉRAL", False, [("👋・bienvenue","text","Présentations"),("💬・général","text","Discussion"),("😂・memes","text","Memes"),("🎙️・vocal-lobby","voice","")]),
            ("🎮 COMPÉTITIF", False, [("🏆・classement","text","Rangs"),("📋・lfg","text","Cherche équipe"),("📊・stats","text","Stats"),("🎙️・team-vocal","voice",""),("🎙️・scrim-vocal","voice","")]),
            ("🎯 GUIDES", False, [("💡・tips","text","Tips"),("🗺️・maps","text","Callouts"),("🔧・setups","text","Config")]),
            ("🎫 TICKETS", False, [("🎫・support","text","Ouvre un ticket ici")]),
            ("🛠️ STAFF", True, [("🔧・staff-chat","text","Staff privé"),("📝・logs-mod","text","Logs mod"),("📋・logs-tickets","text","Logs tickets")]),
        ],
    },
    {
        "id": "minecraft", "emoji": "⛏️",
        "keywords": ["minecraft","mc","survie","survival","craft","blocs","redstone","skyblock","factions","smp"],
        "name_hint": "⛏️ Minecraft",
        "description": "Communauté Minecraft — builds, commerce, events",
        "roles": [
            {"name": "👑 Admin",       "color": discord.Color.red(),        "hoist": True},
            {"name": "🛡️ Modérateur",  "color": discord.Color.blue(),       "hoist": True},
            {"name": "🔨 Modo Jr",     "color": discord.Color.from_rgb(80,100,200), "hoist": True},
            {"name": "💎 Diamant",     "color": discord.Color.teal(),       "hoist": True},
            {"name": "⛏️ Joueur",      "color": discord.Color.green(),      "hoist": True},
            {"name": "🌱 Nouveau",     "color": discord.Color.greyple(),    "hoist": False},
            {"name": "🤖 Bot",         "color": discord.Color.from_rgb(85,85,85), "hoist": False},
            {"name": "Muted",          "color": discord.Color.dark_grey(),  "hoist": False},
        ],
        "structure": [
            ("📢 INFORMATIONS", False, [("📌・règles","text","Règles"),("📣・annonces","text","Annonces"),("🗺️・carte-dynmap","text","Dynmap"),("🔗・ip-serveur","text","IP")]),
            ("💬 GÉNÉRAL", False, [("👋・présentations","text","Présente-toi"),("💬・général","text","Discussion"),("😂・memes","text","Memes"),("🎙️・vocal-général","voice","")]),
            ("⛏️ SURVIE", False, [("🏗️・constructions","text","Builds"),("💰・commerce","text","Ventes"),("🆘・entraide","text","Questions"),("🎙️・vocal-craft","voice","")]),
            ("🗺️ AVENTURE", False, [("🗡️・boss-fights","text","Raids"),("🏰・events","text","Events"),("🏆・classement","text","Top joueurs")]),
            ("🎫 TICKETS", False, [("🎫・support","text","Ouvre un ticket ici")]),
            ("🛠️ STAFF", True, [("🔧・staff-chat","text","Staff privé"),("📝・logs-mod","text","Logs mod"),("📋・logs-tickets","text","Logs tickets")]),
        ],
    },
    {
        "id": "anime", "emoji": "🌸",
        "keywords": ["anime","manga","otaku","japan","japon","weeb","cosplay","naruto","dbz","onepiece","aot","jjk"],
        "name_hint": "🌸 Anime & Manga",
        "description": "Communauté anime — discussion, fanarts, watchlist",
        "roles": [
            {"name": "👑 Owner",   "color": discord.Color.red(),     "hoist": True},
            {"name": "🛡️ Modo",   "color": discord.Color.blue(),    "hoist": True},
            {"name": "🔨 Modo Jr","color": discord.Color.from_rgb(80,100,200), "hoist": True},
            {"name": "⭐ Senpai", "color": discord.Color.gold(),    "hoist": True},
            {"name": "🌸 Otaku",  "color": discord.Color.magenta(), "hoist": True},
            {"name": "👀 Lurker", "color": discord.Color.greyple(), "hoist": False},
            {"name": "🤖 Bot",    "color": discord.Color.from_rgb(85,85,85), "hoist": False},
            {"name": "Muted",     "color": discord.Color.dark_grey(),"hoist": False},
        ],
        "structure": [
            ("📢 INFORMATIONS", False, [("📌・règles","text","Règles"),("📣・annonces","text","Annonces"),("🗓️・sorties","text","Sorties semaine")]),
            ("💬 GÉNÉRAL", False, [("👋・présentations","text","Présente-toi"),("💬・général","text","Discussion"),("😂・memes","text","Memes"),("🎨・fanarts","text","Fanarts"),("🎙️・vocal-général","voice","")]),
            ("📺 DISCUSSION", False, [("🔥・en-cours","text","Saison"),("📖・manga","text","Manga"),("💬・spoilers","text","Spoilers"),("🏆・top-animes","text","Recommandations")]),
            ("🎮 ACTIVITIES", False, [("🎌・quiz-anime","text","Quiz"),("🎵・ost-musique","text","OST"),("📋・watchlist","text","Watchlist"),("🎙️・vocal-watch","voice","")]),
            ("🎫 TICKETS", False, [("🎫・support","text","Ouvre un ticket ici")]),
            ("🛠️ STAFF", True, [("🔧・staff-chat","text","Staff privé"),("📝・logs-mod","text","Logs mod"),("📋・logs-tickets","text","Logs tickets")]),
        ],
    },
    {
        "id": "musique", "emoji": "🎵",
        "keywords": ["music","musique","rap","hiphop","hip-hop","trap","rnb","prod","beat","beatmaker","dj","rock","metal","edm","playlist","spotify","soundcloud"],
        "name_hint": "🎵 Musique",
        "description": "Communauté musicale — partage, genres, prods",
        "roles": [
            {"name": "👑 Owner",   "color": discord.Color.red(),     "hoist": True},
            {"name": "🛡️ Modo",   "color": discord.Color.blue(),    "hoist": True},
            {"name": "🔨 Modo Jr","color": discord.Color.from_rgb(80,100,200), "hoist": True},
            {"name": "🎤 Artiste","color": discord.Color.gold(),    "hoist": True},
            {"name": "🎧 Auditeur","color":discord.Color.green(),   "hoist": True},
            {"name": "🤖 Bot",    "color": discord.Color.from_rgb(85,85,85), "hoist": False},
            {"name": "Muted",     "color": discord.Color.dark_grey(),"hoist": False},
        ],
        "structure": [
            ("📢 INFORMATIONS", False, [("📌・règles","text","Règles"),("📣・annonces","text","Annonces"),("🆕・sorties","text","Sorties")]),
            ("💬 GÉNÉRAL", False, [("👋・bienvenue","text","Présentations"),("💬・général","text","Discussion"),("😂・memes","text","Memes"),("🎙️・vocal-chill","voice","")]),
            ("🎵 MUSIQUE", False, [("🎧・partage-musique","text","Sons"),("🏆・top-tracks","text","Top"),("🎤・freestyles","text","Freestyles"),("🎹・productions","text","Prods"),("🎙️・session-vocal","voice","")]),
            ("📊 GENRES", False, [("🔥・rap-trap","text","Rap & Trap"),("🎸・rock-metal","text","Rock & Metal"),("🎛️・edm-electro","text","EDM")]),
            ("🎫 TICKETS", False, [("🎫・support","text","Ouvre un ticket ici")]),
            ("🛠️ STAFF", True, [("🔧・staff-chat","text","Staff privé"),("📝・logs-mod","text","Logs mod"),("📋・logs-tickets","text","Logs tickets")]),
        ],
    },
    {
        "id": "dev", "emoji": "💻",
        "keywords": ["dev","code","coding","python","javascript","java","rust","web","développeur","programmation","github","tech","it","informatique","hacking","cyber","ai","ml"],
        "name_hint": "💻 Dev & Tech",
        "description": "Communauté développeurs — aide, projets, code review",
        "roles": [
            {"name": "👑 Admin",      "color": discord.Color.red(),        "hoist": True},
            {"name": "🛡️ Modo",      "color": discord.Color.blue(),       "hoist": True},
            {"name": "🔨 Modo Jr",   "color": discord.Color.from_rgb(80,100,200), "hoist": True},
            {"name": "🧠 Senior Dev","color": discord.Color.gold(),       "hoist": True},
            {"name": "💻 Dev",       "color": discord.Color.green(),      "hoist": True},
            {"name": "🌱 Débutant",  "color": discord.Color.greyple(),    "hoist": False},
            {"name": "🤖 Bot",       "color": discord.Color.from_rgb(85,85,85), "hoist": False},
            {"name": "Muted",        "color": discord.Color.dark_grey(),  "hoist": False},
        ],
        "structure": [
            ("📢 INFORMATIONS", False, [("📌・règles","text","Règles"),("📣・annonces","text","Annonces"),("🔗・ressources","text","Liens")]),
            ("💬 GÉNÉRAL", False, [("👋・présentations","text","Stack"),("💬・général","text","Discussion"),("😂・memes-dev","text","Memes"),("🎙️・vocal-général","voice","")]),
            ("💻 DEV", False, [("🆘・aide-code","text","Aide"),("🐛・debug","text","Bugs"),("🚀・projets","text","Projets"),("📋・code-review","text","Review"),("🎙️・pair-programming","voice","")]),
            ("🛠️ TECH", False, [("🐍・python","text","Python"),("🌐・web","text","Web"),("🔐・cyber","text","Cyber"),("🤖・ia-ml","text","IA & ML")]),
            ("🎫 TICKETS", False, [("🎫・support","text","Ouvre un ticket ici")]),
            ("🛠️ STAFF", True, [("🔧・staff-chat","text","Staff privé"),("📝・logs-mod","text","Logs mod"),("📋・logs-tickets","text","Logs tickets")]),
        ],
    },
    {
        "id": "ecole", "emoji": "📚",
        "keywords": ["étudiant","student","école","lycée","université","cours","révision","bac","bts","iut","master","fac","classe","promo","scolaire","devoirs"],
        "name_hint": "📚 École & Études",
        "description": "Serveur scolaire — entraide, cours, révisions",
        "roles": [
            {"name": "👑 Admin",   "color": discord.Color.red(),     "hoist": True},
            {"name": "🛡️ Modo",   "color": discord.Color.blue(),    "hoist": True},
            {"name": "🎓 Major",  "color": discord.Color.gold(),    "hoist": True},
            {"name": "📚 Étudiant","color": discord.Color.green(),  "hoist": True},
            {"name": "🌱 Nouveau","color": discord.Color.greyple(), "hoist": False},
            {"name": "🤖 Bot",    "color": discord.Color.from_rgb(85,85,85), "hoist": False},
            {"name": "Muted",     "color": discord.Color.dark_grey(),"hoist": False},
        ],
        "structure": [
            ("📢 INFORMATIONS", False, [("📌・règles","text","Règles"),("📣・annonces","text","Annonces"),("🗓️・planning","text","Planning")]),
            ("💬 GÉNÉRAL", False, [("👋・présentations","text","Présente-toi"),("💬・général","text","Discussion"),("🎉・hors-sujet","text","HS"),("🎙️・vocal-général","voice","")]),
            ("📚 COURS", False, [("🆘・entraide","text","Aide"),("📝・partage-cours","text","Notes"),("📋・devoirs","text","Devoirs"),("🎙️・révision-vocal","voice",""),("🎙️・travail-groupe","voice","")]),
            ("🎓 RESSOURCES", False, [("🔗・liens-utiles","text","Ressources"),("📖・annales","text","Annales"),("💡・astuces","text","Méthodes")]),
            ("🎫 TICKETS", False, [("🎫・support","text","Ouvre un ticket ici")]),
            ("🛠️ STAFF", True, [("🔧・staff-chat","text","Staff privé"),("📝・logs-mod","text","Logs mod"),("📋・logs-tickets","text","Logs tickets")]),
        ],
    },
    {
        "id": "sab", "emoji": "🧠",
        "keywords": ["steal","brainrot","brainrots","sab","roblox","steal a brainrot","brainrot roblox","stealing","trade brainrot","moonvalues"],
        "name_hint": "🧠 Steal a Brainrot",
        "description": "Serveur officiel SAB — trade, hunting, community",
        "roles": [
            {"name": "👑 Owner",             "color": discord.Color.from_rgb(255, 50,  50),  "hoist": True},
            {"name": "⚡ Co-Owner",          "color": discord.Color.from_rgb(255,120,   0),  "hoist": True},
            {"name": "🛡️ Modérateur",        "color": discord.Color.from_rgb( 88,101, 242),  "hoist": True},
            {"name": "🔨 Modérateur Jr",     "color": discord.Color.from_rgb(100,120, 220),  "hoist": True},
            {"name": "🤖 Helper",            "color": discord.Color.from_rgb( 87,242, 135),  "hoist": True},
            {"name": "💎 Trader Légendaire", "color": discord.Color.from_rgb(255,215,   0),  "hoist": True},
            {"name": "🔥 Trader Pro",        "color": discord.Color.from_rgb(255,140,   0),  "hoist": True},
            {"name": "⚔️ Trader Confirmé",  "color": discord.Color.from_rgb(200,100,   0),  "hoist": True},
            {"name": "🧠 Brainrot Master",   "color": discord.Color.from_rgb(163, 73, 164),  "hoist": True},
            {"name": "🌟 Collectionneur",    "color": discord.Color.from_rgb(255,200,  80),  "hoist": True},
            {"name": "🎯 Hunter Pro",        "color": discord.Color.from_rgb( 50,200, 150),  "hoist": True},
            {"name": "📊 Analyste",          "color": discord.Color.from_rgb( 80,160, 220),  "hoist": True},
            {"name": "🎨 Créateur",          "color": discord.Color.from_rgb(220, 80, 180),  "hoist": True},
            {"name": "🎙️ Streamer",          "color": discord.Color.from_rgb(145, 70, 255),  "hoist": True},
            {"name": "⭐ VIP",              "color": discord.Color.from_rgb(255,223,   0),  "hoist": True},
            {"name": "🎮 Membre",            "color": discord.Color.from_rgb( 32,178, 170),  "hoist": True},
            {"name": "🌱 Nouveau",           "color": discord.Color.greyple(),               "hoist": False},
            {"name": "🤖 Bot",              "color": discord.Color.from_rgb( 85, 85,  85),  "hoist": False},
            {"name": "🔇 Muted",            "color": discord.Color.dark_grey(),             "hoist": False},
            {"name": "Muted",               "color": discord.Color.dark_grey(),             "hoist": False},
        ],
        "structure": [
            ("📢 ── INFORMATIONS ──", False, [
                ("📌・règles","text","Règles"),("📣・annonces","text","Annonces"),
                ("🆕・updates-serveur","text","Updates serveur"),("🎮・updates-jeu","text","Updates SAB (auto)"),
                ("🔗・liens-utiles","text","Liens utiles"),("🗳️・suggestions","text","Suggestions"),
            ]),
            ("👋 ── BIENVENUE ──", False, [
                ("👋・présentations","text","Présentations"),("🎭・choix-des-rôles","text","Rôles"),
                ("🏆・objectifs-trades","text","Objectifs"),
            ]),
            ("💬 ── COMMUNAUTÉ ──", False, [
                ("💬・général","text","Discussion"),("🧠・brainrot-talk","text","Brainrots"),
                ("😂・memes-brainrot","text","Memes"),("📸・screenshots","text","Screenshots"),
                ("🎬・clips-et-vidéos","text","Clips"),("🎨・fan-art","text","Fan art"),
                ("🎙️・vocal-général","voice",""),("🎙️・vocal-chill","voice",""),
            ]),
            ("🔄 ── TRADING ──", False, [
                ("📊・tier-list","text","Tier list (+trade)"),("💰・offres-de-trade","text","Offres"),
                ("🤝・recherche-trade","text","Recherche"),("✅・trades-conclus","text","Succès"),
                ("❓・estimation-valeur","text","Estimation"),("⚠️・scam-report","text","Scam"),
                ("📋・blacklist","text","Blacklist"),("🎙️・vocal-trading","voice",""),
            ]),
            ("🧠 ── BRAINROTS ──", False, [
                ("🌟・brainrots-rares","text","Rares"),("🎯・hunting-session","text","Hunt"),
                ("📈・prix-et-valeurs","text","Prix"),("🏅・collection-showcase","text","Collection"),
                ("🆕・nouveaux-brainrots","text","Nouveaux"),
            ]),
            ("🎮 ── GAMEPLAY ──", False, [
                ("💡・tips-et-tricks","text","Tips"),("🗺️・strategies","text","Strats"),
                ("🏆・leaderboard","text","Classement"),("🆘・entraide-jeu","text","Aide"),
                ("🎯・events-jeu","text","Events"),("🤖・commandes-bot","text","Commandes"),
                ("🎙️・vocal-gaming","voice",""),("🎙️・vocal-farm","voice",""),
            ]),
            ("🎫 ── TICKETS ──", False, [("🎫・support","text","Ouvre un ticket ici")]),
            ("⭐ ── VIP ──", True, [
                ("💎・vip-lounge","text","VIP Lounge"),("🔥・vip-trades","text","VIP Trades"),("🎙️・vocal-vip","voice",""),
            ]),
            ("🛠️ ── STAFF ──", True, [
                ("🔧・staff-général","text","Staff"),("📋・staff-todo","text","Todo"),
                ("🚨・reports","text","Reports"),("📝・logs-modération","text","Logs mod"),
                ("📋・logs-tickets","text","Logs tickets"),("🎙️・vocal-staff","voice",""),
            ]),
        ],
    },
    {
        "id": "stream", "emoji": "🎬",
        "keywords": ["stream","streaming","streamer","twitch","youtube","tiktok","content","creator","live","vod","clip","highlight","sub","viewer","follow","yt","youtubeur","createur","contenu"],
        "name_hint": "🎬 Streaming & Contenu",
        "description": "Serveur créateur de contenu — lives, clips, communauté",
        "roles": [
            {"name": "👑 Owner",      "color": discord.Color.red(),                    "hoist": True},
            {"name": "🛡️ Modo",       "color": discord.Color.blue(),                   "hoist": True},
            {"name": "🔨 Modo Jr",    "color": discord.Color.from_rgb(80,100,200),     "hoist": True},
            {"name": "💎 VIP",        "color": discord.Color.gold(),                   "hoist": True},
            {"name": "⭐ Abonné",     "color": discord.Color.from_rgb(145,70,255),     "hoist": True},
            {"name": "👀 Spectateur", "color": discord.Color.green(),                  "hoist": True},
            {"name": "🌱 Nouveau",    "color": discord.Color.greyple(),                "hoist": False},
            {"name": "🤖 Bot",        "color": discord.Color.from_rgb(85,85,85),       "hoist": False},
            {"name": "Muted",         "color": discord.Color.dark_grey(),              "hoist": False},
        ],
        "structure": [
            ("📢 INFORMATIONS", False, [("📌・règles","text","Règles"),("📣・annonces","text","Annonces"),("📅・planning-lives","text","Planning"),("🔗・réseaux","text","Liens")]),
            ("💬 COMMUNAUTÉ", False, [("👋・présentations","text","Présente-toi"),("💬・général","text","Discussion"),("😂・memes","text","Memes"),("🎙️・vocal-général","voice","")]),
            ("🎬 CONTENU", False, [("🔴・live-alerts","text","Alerts live"),("🎥・clips","text","Clips"),("📸・screenshots","text","Screenshots"),("💡・idées-contenu","text","Idées"),("🎙️・vocal-live","voice","")]),
            ("⭐ ABONNÉS", True, [("💎・vip-lounge","text","VIP"),("🎁・giveaways","text","GA"),("🎙️・vocal-vip","voice","")]),
            ("🎫 TICKETS", False, [("🎫・support","text","Ouvre un ticket ici")]),
            ("🛠️ STAFF", True, [("🔧・staff-chat","text","Staff privé"),("📝・logs-mod","text","Logs mod"),("📋・logs-tickets","text","Logs tickets")]),
        ],
    },
    {
        "id": "sport", "emoji": "⚽",
        "keywords": ["sport","foot","football","basketball","basket","tennis","rugby","nba","nfl","ligue1","liga","fifa","efootball","fc24","ufc","mma","boxe","f1","formule1","pronostic","bet","paris"],
        "name_hint": "⚽ Sport & eSport",
        "description": "Communauté sport — résultats, pronostics, débats",
        "roles": [
            {"name": "👑 Admin",      "color": discord.Color.red(),                    "hoist": True},
            {"name": "🛡️ Modo",       "color": discord.Color.blue(),                   "hoist": True},
            {"name": "🔨 Modo Jr",    "color": discord.Color.from_rgb(80,100,200),     "hoist": True},
            {"name": "🏆 Expert",     "color": discord.Color.gold(),                   "hoist": True},
            {"name": "⚽ Passionné",  "color": discord.Color.green(),                  "hoist": True},
            {"name": "🌱 Nouveau",    "color": discord.Color.greyple(),                "hoist": False},
            {"name": "🤖 Bot",        "color": discord.Color.from_rgb(85,85,85),       "hoist": False},
            {"name": "Muted",         "color": discord.Color.dark_grey(),              "hoist": False},
        ],
        "structure": [
            ("📢 INFORMATIONS", False, [("📌・règles","text","Règles"),("📣・annonces","text","Annonces"),("📅・calendrier","text","Calendrier")]),
            ("💬 GÉNÉRAL", False, [("👋・bienvenue","text","Présentations"),("💬・général","text","Discussion"),("😂・memes-sport","text","Memes"),("🎙️・vocal-général","voice","")]),
            ("⚽ SPORT", False, [("🔥・résultats","text","Scores"),("📊・classements","text","Classements"),("💬・débats","text","Débats"),("🔮・pronostics","text","Pronos"),("🎙️・vocal-match","voice","")]),
            ("🎮 ESPORT", False, [("🏆・esport-résultats","text","eSport"),("🎯・picks","text","Picks"),("📋・tournois","text","Tournois")]),
            ("🎫 TICKETS", False, [("🎫・support","text","Ouvre un ticket ici")]),
            ("🛠️ STAFF", True, [("🔧・staff-chat","text","Staff privé"),("📝・logs-mod","text","Logs mod"),("📋・logs-tickets","text","Logs tickets")]),
        ],
    },
    {
        "id": "crypto", "emoji": "💰",
        "keywords": ["crypto","bitcoin","btc","ethereum","eth","nft","defi","web3","blockchain","binance","coinbase","altcoin","trading","investissement","solana","sol","bnb","xrp","finance","bourse","action","trader","investir"],
        "name_hint": "💰 Crypto & Finance",
        "description": "Communauté crypto — signaux, analyse, trading",
        "roles": [
            {"name": "👑 Admin",      "color": discord.Color.red(),                    "hoist": True},
            {"name": "🛡️ Modo",       "color": discord.Color.blue(),                   "hoist": True},
            {"name": "🔨 Modo Jr",    "color": discord.Color.from_rgb(80,100,200),     "hoist": True},
            {"name": "🐋 Whale",      "color": discord.Color.gold(),                   "hoist": True},
            {"name": "📈 Trader",     "color": discord.Color.from_rgb(0,200,100),      "hoist": True},
            {"name": "🌱 Débutant",   "color": discord.Color.greyple(),                "hoist": False},
            {"name": "🤖 Bot",        "color": discord.Color.from_rgb(85,85,85),       "hoist": False},
            {"name": "Muted",         "color": discord.Color.dark_grey(),              "hoist": False},
        ],
        "structure": [
            ("📢 INFORMATIONS", False, [("📌・règles","text","Règles"),("📣・annonces","text","Annonces"),("⚠️・disclaimer","text","Disclaimer")]),
            ("💬 GÉNÉRAL", False, [("👋・bienvenue","text","Présentations"),("💬・général","text","Discussion"),("😂・memes-crypto","text","Memes"),("🎙️・vocal-général","voice","")]),
            ("📈 TRADING", False, [("📊・analyses","text","Analyses TA"),("🚀・signaux","text","Signaux"),("🔥・pumps","text","Pumps/Dumps"),("💬・stratégies","text","Strats"),("🎙️・vocal-trading","voice","")]),
            ("🪙 COINS", False, [("₿・bitcoin","text","BTC"),("🔷・ethereum","text","ETH"),("🌊・altcoins","text","Altcoins"),("🎨・nft","text","NFT"),("🏗️・defi","text","DeFi")]),
            ("🐋 WHALES", True, [("💎・whale-chat","text","Whale only"),("📊・portfolio","text","Portfolios"),("🎙️・vocal-whale","voice","")]),
            ("🎫 TICKETS", False, [("🎫・support","text","Ouvre un ticket ici")]),
            ("🛠️ STAFF", True, [("🔧・staff-chat","text","Staff privé"),("📝・logs-mod","text","Logs mod"),("📋・logs-tickets","text","Logs tickets")]),
        ],
    },
    {
        "id": "roleplay", "emoji": "🎭",
        "keywords": ["roleplay","rp","role play","roleplaying","litteraire","ecriture","writing","fiction","fantasy","medieval","narratif","narrative","forum","personnage","character","lore","univers","fnt","fantaisie","contemporain","ville","moderne","casual","noirval"],
        "name_hint": "🎭 Roleplay Ville Moderne",
        "description": "Serveur RP contemporain casual — ville fictive, quartiers, gangs, drama",
        "roles": [
            # STAFF
            {"name": "👑 Fondateur",             "color": discord.Color.from_rgb(255,215,  0), "hoist": True},
            {"name": "🌟 Co-Fondateur",          "color": discord.Color.from_rgb(255,165,  0), "hoist": True},
            {"name": "⚡ Grand Administrateur",  "color": discord.Color.from_rgb(220, 20, 60), "hoist": True},
            {"name": "🛡️ Administrateur",        "color": discord.Color.from_rgb(180, 10, 40), "hoist": True},
            {"name": "🔰 Responsable Staff",     "color": discord.Color.from_rgb(148,  0,211), "hoist": True},
            {"name": "✍️ Maître du Jeu",          "color": discord.Color.from_rgb(138, 43,226), "hoist": True},
            {"name": "🛠️ Développeur",           "color": discord.Color.from_rgb( 30,144,255), "hoist": True},
            {"name": "🧑‍⚖️ Modérateur Chef",      "color": discord.Color.from_rgb( 88,101,242), "hoist": True},
            {"name": "🛡️ Modérateur",            "color": discord.Color.from_rgb( 60, 80,220), "hoist": True},
            {"name": "🔎 Modérateur Adjoint",    "color": discord.Color.from_rgb( 40, 60,180), "hoist": True},
            {"name": "🎓 Helper Senior",         "color": discord.Color.from_rgb(  0,200,150), "hoist": True},
            {"name": "🤝 Helper",                "color": discord.Color.from_rgb(  0,170,120), "hoist": True},
            {"name": "🌱 Helper Stagiaire",      "color": discord.Color.from_rgb(  0,140, 90), "hoist": True},
            {"name": "🎨 Graphiste",             "color": discord.Color.from_rgb(255, 80,180), "hoist": False},
            {"name": "📢 Animateur",             "color": discord.Color.from_rgb(255,140,  0), "hoist": False},
            {"name": "📸 Photographe RP",        "color": discord.Color.from_rgb(200,100,200), "hoist": False},
            {"name": "📋 Validateur Fiches",     "color": discord.Color.from_rgb(100,180,100), "hoist": False},
            # GRADES RP
            {"name": "💎 Vétéran",               "color": discord.Color.from_rgb(100,220,255), "hoist": True},
            {"name": "⭐ Habitué",               "color": discord.Color.from_rgb(255,200, 50), "hoist": True},
            {"name": "💬 Roleplayer",            "color": discord.Color.from_rgb(100,180,255), "hoist": True},
            {"name": "🌱 Nouveau",               "color": discord.Color.greyple(),             "hoist": True},
            # MÉTIERS
            {"name": "👮 Policier",              "color": discord.Color.from_rgb( 50,100,200), "hoist": False},
            {"name": "🚑 Médecin",               "color": discord.Color.from_rgb(240,240,240), "hoist": False},
            {"name": "⚖️ Avocat",                "color": discord.Color.from_rgb(200,170, 80), "hoist": False},
            {"name": "🎤 Artiste",               "color": discord.Color.from_rgb(220, 80,180), "hoist": False},
            {"name": "📰 Journaliste",           "color": discord.Color.from_rgb(180,180,180), "hoist": False},
            {"name": "💻 Hacker",                "color": discord.Color.from_rgb(  0,220, 80), "hoist": False},
            {"name": "💰 Businessman",           "color": discord.Color.from_rgb(200,160, 20), "hoist": False},
            {"name": "🕵️ Détective",             "color": discord.Color.from_rgb( 80, 60, 40), "hoist": False},
            {"name": "🎓 Étudiant",              "color": discord.Color.from_rgb( 80,180,120), "hoist": False},
            {"name": "🍳 Cuisinier",             "color": discord.Color.from_rgb(220,120, 40), "hoist": False},
            {"name": "🏠 Sans-abri",             "color": discord.Color.from_rgb( 80, 80, 80), "hoist": False},
            # TECHNIQUE
            {"name": "🤖 Bot",                   "color": discord.Color.from_rgb( 85, 85, 85), "hoist": False},
            {"name": "Muted",                    "color": discord.Color.dark_grey(),            "hoist": False},
        ],
        "structure": [
            ("📋 ── SERVEUR ──", False, [
                ("📌・règles",               "text", "Règles du serveur"),
                ("📣・annonces",             "text", "Annonces importantes"),
                ("🗺️・lore-noirval",         "text", "Présentation de la ville de Noirval"),
                ("📝・fiches-persos",        "text", "Dépose ta fiche personnage ici"),
                ("✅・persos-acceptés",      "text", "Personnages validés par le staff"),
                ("💡・suggestions",          "text", "Suggestions"),
            ]),
            ("💬 ── HORS-JEU ──", False, [
                ("👋・présentations",        "text", "Présente-toi"),
                ("💬・général-ooc",          "text", "Discussion hors RP"),
                ("😂・memes",                "text", "Memes & fun"),
                ("🖼️・galerie-persos",       "text", "Photos & visuels de persos"),
                ("🎙️・vocal-ooc",            "voice", ""),
            ]),
            ("🏙️ ── CENTRE-VILLE ──", False, [
                ("🏙️・rue-principale",       "text", "La rue principale de Noirval"),
                ("☕・café-le-refuge",       "text", "Café Le Refuge — ambiance calme"),
                ("🍺・bar-le-néon",          "text", "Bar Le Néon — nuits agitées"),
                ("🛒・centre-commercial",    "text", "Centre commercial Nova"),
                ("🎭・salle-de-concert",     "text", "Salle de concert & théâtre"),
                ("🏦・banque-nationale",     "text", "Banque Nationale de Noirval"),
                ("🎙️・vocal-centre",         "voice", ""),
            ]),
            ("💎 ── QUARTIER EST — RICHE ──", False, [
                ("🌆・avenue-des-luxes",     "text", "Boutiques de luxe & galeries d'art"),
                ("🍽️・le-cygne-noir",        "text", "Restaurant gastronomique Le Cygne Noir"),
                ("🏊・club-élite",           "text", "Club Privé Élite — membres only"),
                ("🏢・tour-aether",          "text", "Tour Aether — sièges sociaux"),
                ("🎙️・vocal-est",            "voice", ""),
            ]),
            ("🧱 ── QUARTIER OUEST — POPULAIRE ──", False, [
                ("🧱・cité-des-tours",       "text", "La Cité des Tours — HLM"),
                ("🏪・épicerie-sami",        "text", "Épicerie Sami — ouverte 24h/24"),
                ("⚽・terrain-vague",        "text", "Terrain vague — point de rassemblement"),
                ("🎤・spot-freestyle",       "text", "Spot freestyle & graffitis"),
                ("🎙️・vocal-ouest",          "voice", ""),
            ]),
            ("🔍 ── LIEUX OFFICIELS ──", False, [
                ("🚓・commissariat",         "text", "Commissariat Central"),
                ("🏥・hôpital-sainte-croix", "text", "Hôpital Sainte-Croix"),
                ("⚖️・palais-de-justice",    "text", "Palais de Justice"),
                ("🎓・université",           "text", "Université de Noirval"),
                ("🌉・pont-des-soupirs",     "text", "Pont des Soupirs — rencontres nocturnes"),
                ("🌲・parc-municipal",       "text", "Parc Municipal"),
                ("🚇・stations-métro",       "text", "Réseau de métro"),
                ("🎙️・vocal-lieux",          "voice", ""),
            ]),
            ("🎉 ── ÉVÉNEMENTS ──", False, [
                ("🎉・events-rp",            "text", "Événements en cours"),
                ("📰・journal-de-noirval",   "text", "Journal local — news in-game"),
                ("🏆・meilleurs-moments",    "text", "Meilleurs moments RP"),
            ]),
            ("🎫 ── SUPPORT ──", False, [
                ("🎫・support",              "text", "Ouvre un ticket ici"),
            ]),
            ("👑 ══ DIRECTION ══", True, [
                ("👑・fondateurs",           "text", "Salon privé Fondateurs & Co-fondateurs"),
                ("⚡・grand-admin-chat",    "text", "Discussion Grands Administrateurs"),
                ("🔐・décisions-haute-dir", "text", "Décisions importantes de la direction"),
                ("📊・bilan-serveur",       "text", "Stats et bilan hebdomadaire"),
                ("🗳️・votes-direction",     "text", "Votes internes direction"),
                ("🎙️・vocal-direction",     "voice", "Vocal Direction"),
            ]),
            ("🛡️ ══ ADMINISTRATION ══", True, [
                ("🛡️・admin-général",       "text", "Chat général admins"),
                ("📋・admin-todo",          "text", "Liste des tâches admins"),
                ("🔧・admin-outils",        "text", "Commandes & outils admins"),
                ("📣・admin-annonces",      "text", "Annonces internes admins"),
                ("🗳️・votes-admin",         "text", "Votes admins"),
                ("🎙️・vocal-admin",         "voice", "Vocal Admin"),
            ]),
            ("🛠️ ══ STAFF GÉNÉRAL ══", True, [
                ("💬・staff-général",       "text", "Discussion générale staff"),
                ("📋・staff-todo",          "text", "Todo & missions du staff"),
                ("📣・staff-annonces",      "text", "Annonces du staff"),
                ("🤝・recrutement-staff",   "text", "Candidatures & recrutement staff"),
                ("📝・staff-suggestions",   "text", "Suggestions internes staff"),
                ("🏆・staff-récompenses",   "text", "Récompenses & recognition staff"),
                ("😂・staff-détente",       "text", "Salon détente staff"),
                ("🎮・staff-gaming",        "text", "Gaming & fun staff"),
                ("🎙️・vocal-staff",         "voice", "Vocal Staff"),
                ("🎙️・vocal-réunion",       "voice", "Réunion Staff"),
                ("🎙️・vocal-afk-staff",     "voice", "AFK Staff"),
            ]),
            ("🔎 ══ MODÉRATION ══", True, [
                ("🔎・mod-général",         "text", "Chat modérateurs"),
                ("📋・mod-todo",            "text", "Todo modération"),
                ("🚨・signalements",        "text", "Signalements membres"),
                ("⚠️・sanctions",           "text", "Historique des sanctions"),
                ("🗳️・votes-sanctions",     "text", "Votes pour sanctions importantes"),
                ("🧾・rapports-mod",        "text", "Rapports incidents"),
                ("🔇・mutes-actifs",        "text", "Liste des mutes en cours"),
                ("🎙️・vocal-mod",           "voice", "Vocal Modération"),
            ]),
            ("✍️ ══ MAÎTRES DU JEU ══", True, [
                ("✍️・mj-général",          "text", "Chat MJ"),
                ("🗺️・lore-dev",            "text", "Développement du lore"),
                ("📅・planning-events",     "text", "Planning des événements RP"),
                ("🎭・events-en-cours",     "text", "Gestion des events en cours"),
                ("📝・validation-fiches",   "text", "Validation des fiches persos"),
                ("📖・archives-lore",       "text", "Archives & documents lore"),
                ("🎙️・vocal-mj",            "voice", "Vocal MJ"),
            ]),
            ("🤝 ══ HELPERS ══", True, [
                ("🤝・helper-général",      "text", "Chat helpers"),
                ("📋・helper-todo",         "text", "Missions helpers"),
                ("❓・questions-membres",   "text", "Questions des membres à traiter"),
                ("📚・ressources-helper",   "text", "Ressources & guides pour helpers"),
                ("🎙️・vocal-helper",        "voice", "Vocal Helper"),
            ]),
            ("📝 ══ LOGS ══", True, [
                ("📝・logs-modération",     "text", "Logs des actions de modération"),
                ("📋・logs-tickets",        "text", "Logs des tickets fermés"),
                ("👤・logs-membres",        "text", "Logs arrivées & départs"),
                ("✏️・logs-messages",       "text", "Logs éditions & suppressions"),
                ("🔑・logs-rôles",          "text", "Logs ajout & retrait de rôles"),
                ("🚨・logs-alertes",        "text", "Alertes automatiques bot"),
            ]),
        ],
    },
    {
        "id": "generic", "emoji": "🏠",
        "keywords": [],
        "name_hint": "🏠 Mon Serveur",
        "description": "Template générique polyvalent",
        "roles": [
            {"name": "👑 Owner",      "color": discord.Color.red(),        "hoist": True},
            {"name": "🛡️ Modérateur","color": discord.Color.blue(),       "hoist": True},
            {"name": "🔨 Modo Jr",   "color": discord.Color.from_rgb(80,100,200), "hoist": True},
            {"name": "⭐ VIP",        "color": discord.Color.gold(),       "hoist": True},
            {"name": "💬 Membre",    "color": discord.Color.green(),      "hoist": True},
            {"name": "🌱 Nouveau",   "color": discord.Color.greyple(),    "hoist": False},
            {"name": "🤖 Bot",       "color": discord.Color.from_rgb(85,85,85), "hoist": False},
            {"name": "Muted",        "color": discord.Color.dark_grey(),  "hoist": False},
        ],
        "structure": [
            ("📢 INFORMATIONS", False, [("📌・règles","text","Règles"),("📣・annonces","text","Annonces"),("🔗・liens-utiles","text","Liens")]),
            ("💬 GÉNÉRAL", False, [("👋・bienvenue","text","Présentations"),("💬・général","text","Discussion"),("😂・memes","text","Memes"),("🎙️・vocal-général","voice","")]),
            ("🎯 ACTIVITÉS", False, [("🏆・events","text","Events"),("💡・suggestions","text","Suggestions"),("🆘・entraide","text","Aide"),("🎙️・vocal-2","voice","")]),
            ("🎫 TICKETS", False, [("🎫・support","text","Ouvre un ticket ici")]),
            ("🛠️ ADMINISTRATION", True, [("🔧・staff-chat","text","Staff privé"),("📝・logs-mod","text","Logs mod"),("📋・logs-tickets","text","Logs tickets")]),
        ],
    },
]

SEMANTIC_MAP = {
    0: ["game","gaming","gamer","jeu","jouer","play","fps","tir","shoot","shooter","sniper","cs","cs2","csgo","valorant","fortnite","warzone","cod","apex","overwatch","ow2","rainbow","r6","pubg","esport","esports","compet","competitive","ranked","rank","team","clan","squad","gg","clutch","montage","clip","pro","noob","aim","headshot","frag"],
    1: ["minecraft","mc","mine","craft","creeper","steve","survie","survival","creatif","creative","skyblock","sky","faction","factions","prison","kitpvp","redstone","build","construction","blocs","bloc","nether","end","pvp","smp","vanilla","modpack","mod"],
    2: ["anime","manga","otaku","weeb","waifu","senpai","japon","japan","japonais","kawaii","nani","naruto","sasuke","goku","luffy","onepiece","dragonball","dbz","aot","titan","jjk","jujutsu","demon","bleach","fairy","tail","hxh","hunter","mha","hero","isekai","shounen","seinen","cosplay","figure","figurine"],
    3: ["music","musique","son","sons","audio","rap","rapper","rappeur","freestyle","lyrics","paroles","hiphop","hip hop","hip-hop","trap","drill","rnb","rock","metal","punk","jazz","pop","kpop","k-pop","edm","electro","techno","house","dj","mix","remix","beat","prod","producteur","beatmaker","studio","spotify","soundcloud","playlist","concert","chanteur","artiste","album","single"],
    4: ["dev","developer","developpeur","code","coding","coder","python","javascript","js","typescript","java","rust","cpp","php","ruby","golang","swift","kotlin","web","frontend","backend","fullstack","react","vue","angular","node","nodejs","api","sql","database","github","git","docker","linux","bash","cyber","hack","hacking","securite","security","pentest","ia","ai","ml","machine learning","data","informatique","it","tech","technologie","programme","script"],
    5: ["etudiant","student","eleve","classe","promo","promotion","ecole","lycee","college","universite","fac","campus","cours","td","tp","dm","devoir","devoirs","revision","revisions","bac","brevet","exam","examen","bts","iut","dut","licence","master","doctorat","prof","professeur","scolaire","maths","physique","chimie","svt","histoire","geo","anglais","espagnol","philosophie"],
    6: ["steal","brainrot","brainrots","sab","roblox","moonvalues","brainrot roblox","stealing","trade brainrot"],
    7: ["stream","streaming","streamer","twitch","youtube","tiktok","content","creator","live","vod","clip","highlight","sub","viewer","follow","yt","youtubeur","createur","contenu"],
    8: ["sport","foot","football","basketball","basket","tennis","rugby","nba","nfl","ligue1","liga","fifa","efootball","fc24","ufc","mma","boxe","f1","formule1","pronostic","bet","paris"],
    9: ["crypto","bitcoin","btc","ethereum","eth","nft","defi","web3","blockchain","binance","coinbase","altcoin","trading","investissement","solana","sol","bnb","xrp","finance","bourse","action","trader","investir"],
    10: ["roleplay","rp","role play","roleplaying","ecriture","writing","fiction","fantasy","medieval","narratif","narrative","forum","personnage","character","lore","univers","fnt","contemporain","ville","moderne","casual","noirval","gang","drama"],
}
THEME_NAMES = {
    0:"Détecté : Space Bot V2",
    1:"Détecté : Gaming FPS",    2:"Détecté : Minecraft",      3:"Détecté : Anime & Manga",
    4:"Détecté : Musique",       5:"Détecté : Dev & Tech",     6:"Détecté : École & Études",
    7:"Détecté : Steal a Brainrot", 8:"Détecté : Streaming",  9:"Détecté : Sport & ésport",
    10:"Détecté : Crypto & Finance", 11:"Détecté : Roleplay Ville Moderne",
}

def _norm(s: str) -> str:
    return ''.join(c for c in unicodedata.normalize('NFD', s.lower()) if unicodedata.category(c) != 'Mn')

def pick_template(prompt: str):
    p_raw = _norm(prompt)
    words = p_raw.split()
    scores = {i: 0 for i in range(len(SERVER_TEMPLATES) - 1)}
    for idx, kws in SEMANTIC_MAP.items():
        for kw in kws:
            kw_n = _norm(kw)
            if kw_n in words: scores[idx] += 3
            elif kw_n in p_raw: scores[idx] += 2
        if sum(1 for kw in kws if _norm(kw) in p_raw) >= 2:
            scores[idx] += 2
    for idx, tpl in enumerate(SERVER_TEMPLATES[:-1]):
        for kw in tpl.get("keywords", []):
            if _norm(kw) in p_raw:
                scores[idx] += 3
    best_idx = max(scores, key=lambda i: scores[i])
    if scores[best_idx] == 0:
        return SERVER_TEMPLATES[-1], "Générique (aucun thème détecté)"
    return SERVER_TEMPLATES[best_idx], THEME_NAMES.get(best_idx, "Thème détecté")

def get_template_by_id(tid: str):
    return next((t for t in SERVER_TEMPLATES if t.get("id") == tid), None)

# ═══════════════════════════════════════════════════════════════
#  EVENTS
# ═══════════════════════════════════════════════════════════════
@bot.event
async def on_ready():
    global last_game_updated
    print(f"✅ Connecté : {bot.user} ({bot.user.id})")

    # Enregistrement des views persistantes
    bot.add_view(TicketPanelView())
    bot.add_view(TicketControlView())
    bot.add_view(TicketCategoryView())
    bot.add_view(GiveawayView())
    print("[VIEWS] Views persistantes enregistrées")

    # ── Chargement du cache des invitations ──────────────────
    for guild in bot.guilds:
        try:
            invites = await guild.invites()
            invite_cache[guild.id] = {inv.code: inv.uses for inv in invites}
        except Exception:
            invite_cache[guild.id] = {}
    print(f"[INVITES] Cache chargé pour {len(bot.guilds)} serveur(s)")

    check_for_update.start()
    giveaway_ticker.start()
    print("[GIVEAWAY] Ticker démarré")
    _gw_load()
    print(f"[GIVEAWAY] {len(giveaways)} giveaway(s) chargé(s) depuis la config")
    _load_live_hierarchie()
    hierarchie_ticker.start()
    print(f"[HIERARCHIE] {len(live_hierarchie_config)} message(s) live chargé(s)")

    # ── Sync des commandes slash ──────────────────────────────
    try:
        synced = await bot.tree.sync()
        print(f"[SLASH] {len(synced)} commandes slash synchronisées")
    except Exception as e:
        print(f"[SLASH] Erreur sync : {e}")
    try:
        async with aiohttp.ClientSession() as s:
            uid             = await get_universe_id(s)
            info            = await get_game_info(s, uid)
            last_game_updated = info.get("updated")
        print(f"[INIT] Dernier update connu : {last_game_updated}")
    except Exception as e:
        print(f"[INIT] Erreur Roblox API : {e}")

    channel = bot.get_channel(CHANNEL_UPDATE_ID)
    if channel:
        e = discord.Embed(
            title="🤖 Steal a Brainrot Bot — En ligne !",
            description=(
                "✅ Surveillance Roblox activée (toutes les 5 min)\n"
                "📊 `.trade` — Valeurs réelles depuis MoonValues\n"
                "🆕 `.update` — Dernière update (API Roblox)\n"
                "🎫 `.ticket panel` — Panneau de tickets\n"
                "📋 `.templates` — Voir tous les templates\n"
                "❓ `.help` — Toutes les commandes"
            ),
            color=0x00FF88, timestamp=datetime.now(timezone.utc)
        )
        await channel.send(embed=e)

    # ── Statut visible sur le profil du bot ──────────────────────
    await bot.change_presence(
        status=discord.Status.online,
        activity=discord.Activity(
            type=discord.ActivityType.watching,
            name=f"{len(bot.guilds)} serveurs | dès 1€/mois 💎"
        )
    )

    # Rotation du statut toutes les 20s
    async def rotate_status():
        statuses = [
            discord.Activity(type=discord.ActivityType.watching,  name=f"{len(bot.guilds)} serveurs | dès 1€/mois 💎"),
            discord.Activity(type=discord.ActivityType.playing,   name="Space Bot V2 | Tickets, Modération & +"),
            discord.Activity(type=discord.ActivityType.listening, name="tes commandes | À partir de 1€ 🔥"),
            discord.Activity(type=discord.ActivityType.watching,  name="ton serveur grandir 🚀 | Space Bot V2"),
            discord.Activity(type=discord.ActivityType.playing,   name="le bot le + complet | Essaie dès maintenant !"),
            discord.Activity(type=discord.ActivityType.listening, name=".help pour tout découvrir 👀"),
            discord.Activity(type=discord.ActivityType.watching,  name="À vie pour 5€ seulement 👑"),
        ]
        idx = 0
        while True:
            await asyncio.sleep(20)
            # Rafraîchit le nombre de serveurs au vol
            statuses[0] = discord.Activity(type=discord.ActivityType.watching, name=f"{len(bot.guilds)} serveurs | dès 1€/mois 💎")
            await bot.change_presence(status=discord.Status.online, activity=statuses[idx % len(statuses)])
            idx += 1

    bot.loop.create_task(rotate_status())















# ═══════════════════════════════════════════════════════════════
#  SYSTÈME DE LOGS
# ═══════════════════════════════════════════════════════════════

# ── Commande de config ───────────────────────────────────────
@bot.command(name="setlogs")
@commands.has_permissions(administrator=True)
async def cmd_setlogs(ctx, channel: discord.TextChannel = None):
    """Définit le salon de logs. +setlogs #salon"""
    ch = channel or ctx.channel
    logs_config[ctx.guild.id] = ch.id
    await ctx.send(embed=discord.Embed(
        description=f"✅ Salon de logs défini sur {ch.mention}",
        color=0x00FF88
    ))

@bot.command(name="setinvitelogs")
@commands.has_permissions(manage_guild=True)
async def cmd_setinvitelogs(ctx, channel: discord.TextChannel = None):
    """Définit le salon dédié aux logs d'invitations. +setinvitelogs #salon"""
    ch = channel or ctx.channel
    invite_logs_config[ctx.guild.id] = ch.id
    await ctx.send(embed=discord.Embed(
        description=f"✅ Salon de logs invitations défini sur {ch.mention}\n"
                    f"Toutes les arrivées/départs avec l'inviteur y seront enregistrés.",
        color=0x5865F2
    ))

# ═══════════════════════════════════════════════════════════════
#  SYSTÈME WELCOME / AU REVOIR
# ═══════════════════════════════════════════════════════════════

@bot.group(name="welcome", invoke_without_command=True)
@commands.has_permissions(manage_guild=True)
async def cmd_welcome(ctx):
    """Affiche la configuration du message de bienvenue."""
    cfg = welcome_get(ctx.guild.id)
    enabled = cfg.get("enabled", False)
    ch_id   = cfg.get("channel_id")
    ch      = ctx.guild.get_channel(ch_id) if ch_id else None
    msg     = cfg.get("message", DEFAULT_WELCOME_MSG)

    e = discord.Embed(
        title="👋  Système de bienvenue",
        color=0x57F289,
        timestamp=datetime.now(timezone.utc)
    )
    e.add_field(name="État",   value="✅ Activé" if enabled else "❌ Désactivé", inline=True)
    e.add_field(name="Salon",  value=ch.mention if ch else "Non défini",          inline=True)
    e.add_field(name="Message actuel", value=f"```{msg}```", inline=False)
    e.add_field(
        name="📝 Variables disponibles",
        value=(
            "`{mention}` → Mention du membre\n"
            "`{username}` → Pseudo Discord\n"
            "`{tag}` → Pseudo#discriminateur\n"
            "`{server}` → Nom du serveur\n"
            "`{count}` → Nombre de membres"
        ),
        inline=False
    )
    e.add_field(
        name="⚙️ Commandes",
        value=(
            "`.welcome set #salon` — Définir le salon\n"
            "`.welcome message Texte...` — Changer le message\n"
            "`.welcome on` — Activer\n"
            "`.welcome off` — Désactiver\n"
            "`.welcome reset` — Remettre le message par défaut\n"
            "`.welcome test` — Tester le message"
        ),
        inline=False
    )
    await ctx.send(embed=e)

@cmd_welcome.command(name="set")
@commands.has_permissions(manage_guild=True)
async def cmd_welcome_set(ctx, channel: discord.TextChannel = None):
    """Définit le salon de bienvenue. .welcome set #salon"""
    ch = channel or ctx.channel
    welcome_set(ctx.guild.id, channel_id=ch.id)
    await ctx.send(embed=embed_success(f"Salon de bienvenue défini sur {ch.mention}"))

@cmd_welcome.command(name="message", aliases=["msg"])
@commands.has_permissions(manage_guild=True)
async def cmd_welcome_message(ctx, *, texte: str):
    """Change le message de bienvenue. Variables: {mention} {username} {server} {count}"""
    welcome_set(ctx.guild.id, message=texte)
    await ctx.send(embed=embed_success(f"Message de bienvenue mis à jour !\n```{texte}```"))

@cmd_welcome.command(name="on", aliases=["enable", "activer"])
@commands.has_permissions(manage_guild=True)
async def cmd_welcome_on(ctx):
    """Active le message de bienvenue."""
    cfg = welcome_get(ctx.guild.id)
    if not cfg.get("channel_id"):
        return await ctx.send(embed=embed_error("Définis d'abord un salon avec `.welcome set #salon`"))
    welcome_set(ctx.guild.id, enabled=True)
    await ctx.send(embed=embed_success("Système de bienvenue **activé** ! ✅"))

@cmd_welcome.command(name="off", aliases=["disable", "désactiver"])
@commands.has_permissions(manage_guild=True)
async def cmd_welcome_off(ctx):
    """Désactive le message de bienvenue."""
    welcome_set(ctx.guild.id, enabled=False)
    await ctx.send(embed=embed_success("Système de bienvenue **désactivé**."))

@cmd_welcome.command(name="reset")
@commands.has_permissions(manage_guild=True)
async def cmd_welcome_reset(ctx):
    """Remet le message de bienvenue par défaut."""
    welcome_set(ctx.guild.id, message=DEFAULT_WELCOME_MSG)
    await ctx.send(embed=embed_success(f"Message remis par défaut :\n```{DEFAULT_WELCOME_MSG}```"))

@cmd_welcome.command(name="test")
@commands.has_permissions(manage_guild=True)
async def cmd_welcome_test(ctx):
    """Envoie un aperçu du message de bienvenue dans ce salon."""
    cfg      = welcome_get(ctx.guild.id)
    msg_tmpl = cfg.get("message", DEFAULT_WELCOME_MSG)
    msg_text = format_wg_message(msg_tmpl, ctx.author)
    we = discord.Embed(
        description=msg_text,
        color=cfg.get("color", 0x57F289),
        timestamp=datetime.now(timezone.utc)
    )
    we.set_author(name=str(ctx.author), icon_url=ctx.author.display_avatar.url)
    we.set_thumbnail(url=ctx.author.display_avatar.url)
    we.set_footer(text=f"{ctx.guild.name} • {ctx.guild.member_count} membres · Aperçu — test")
    await ctx.send(embed=we)


@bot.group(name="goodbye", aliases=["aurevoir", "bye"], invoke_without_command=True)
@commands.has_permissions(manage_guild=True)
async def cmd_goodbye(ctx):
    """Affiche la configuration du message d'au revoir."""
    cfg = goodbye_get(ctx.guild.id)
    enabled = cfg.get("enabled", False)
    ch_id   = cfg.get("channel_id")
    ch      = ctx.guild.get_channel(ch_id) if ch_id else None
    msg     = cfg.get("message", DEFAULT_GOODBYE_MSG)

    e = discord.Embed(
        title="👋  Système d'au revoir",
        color=0xFF4444,
        timestamp=datetime.now(timezone.utc)
    )
    e.add_field(name="État",   value="✅ Activé" if enabled else "❌ Désactivé", inline=True)
    e.add_field(name="Salon",  value=ch.mention if ch else "Non défini",          inline=True)
    e.add_field(name="Message actuel", value=f"```{msg}```", inline=False)
    e.add_field(
        name="📝 Variables disponibles",
        value=(
            "`{mention}` → Mention du membre\n"
            "`{username}` → Pseudo Discord\n"
            "`{tag}` → Pseudo#discriminateur\n"
            "`{server}` → Nom du serveur\n"
            "`{count}` → Nombre de membres"
        ),
        inline=False
    )
    e.add_field(
        name="⚙️ Commandes",
        value=(
            "`.goodbye set #salon` — Définir le salon\n"
            "`.goodbye message Texte...` — Changer le message\n"
            "`.goodbye on` — Activer\n"
            "`.goodbye off` — Désactiver\n"
            "`.goodbye reset` — Remettre le message par défaut\n"
            "`.goodbye test` — Tester le message"
        ),
        inline=False
    )
    await ctx.send(embed=e)

@cmd_goodbye.command(name="set")
@commands.has_permissions(manage_guild=True)
async def cmd_goodbye_set(ctx, channel: discord.TextChannel = None):
    """Définit le salon d'au revoir. .goodbye set #salon"""
    ch = channel or ctx.channel
    goodbye_set(ctx.guild.id, channel_id=ch.id)
    await ctx.send(embed=embed_success(f"Salon d'au revoir défini sur {ch.mention}"))

@cmd_goodbye.command(name="message", aliases=["msg"])
@commands.has_permissions(manage_guild=True)
async def cmd_goodbye_message(ctx, *, texte: str):
    """Change le message d'au revoir."""
    goodbye_set(ctx.guild.id, message=texte)
    await ctx.send(embed=embed_success(f"Message d'au revoir mis à jour !\n```{texte}```"))

@cmd_goodbye.command(name="on", aliases=["enable", "activer"])
@commands.has_permissions(manage_guild=True)
async def cmd_goodbye_on(ctx):
    """Active le message d'au revoir."""
    cfg = goodbye_get(ctx.guild.id)
    if not cfg.get("channel_id"):
        return await ctx.send(embed=embed_error("Définis d'abord un salon avec `.goodbye set #salon`"))
    goodbye_set(ctx.guild.id, enabled=True)
    await ctx.send(embed=embed_success("Système d'au revoir **activé** ! ✅"))

@cmd_goodbye.command(name="off", aliases=["disable", "désactiver"])
@commands.has_permissions(manage_guild=True)
async def cmd_goodbye_off(ctx):
    """Désactive le message d'au revoir."""
    goodbye_set(ctx.guild.id, enabled=False)
    await ctx.send(embed=embed_success("Système d'au revoir **désactivé**."))

@cmd_goodbye.command(name="reset")
@commands.has_permissions(manage_guild=True)
async def cmd_goodbye_reset(ctx):
    """Remet le message d'au revoir par défaut."""
    goodbye_set(ctx.guild.id, message=DEFAULT_GOODBYE_MSG)
    await ctx.send(embed=embed_success(f"Message remis par défaut :\n```{DEFAULT_GOODBYE_MSG}```"))

@cmd_goodbye.command(name="test")
@commands.has_permissions(manage_guild=True)
async def cmd_goodbye_test(ctx):
    """Envoie un aperçu du message d'au revoir dans ce salon."""
    cfg      = goodbye_get(ctx.guild.id)
    msg_tmpl = cfg.get("message", DEFAULT_GOODBYE_MSG)
    msg_text = format_wg_message(msg_tmpl, ctx.author)
    ge = discord.Embed(
        description=msg_text,
        color=cfg.get("color", 0xFF4444),
        timestamp=datetime.now(timezone.utc)
    )
    ge.set_author(name=str(ctx.author), icon_url=ctx.author.display_avatar.url)
    ge.set_thumbnail(url=ctx.author.display_avatar.url)
    ge.set_footer(text=f"{ctx.guild.name} • {ctx.guild.member_count} membres · Aperçu — test")
    await ctx.send(embed=ge)



# ═══════════════════════════════════════════════════════════════
#  COMMANDE — +invite (stats d'invitation d'un joueur)
# ═══════════════════════════════════════════════════════════════

@bot.command(name="invite", aliases=["invites", "inv"])
async def cmd_invite(ctx, member: discord.Member = None):
    """
    Affiche les stats d'invitation d'un membre.
    +invite           → tes propres stats
    +invite @membre   → stats du membre mentionné
    """
    target = member or ctx.author
    g      = ctx.guild
    gs     = invite_stats.get(g.id, {})
    entry  = gs.get(target.id, {"invites": 0, "left": 0, "members": []})

    total_inv  = entry.get("invites", 0)
    total_left = entry.get("left", 0)
    net        = total_inv - total_left
    members_invited = entry.get("members", [])

    # Construire la liste des membres invités encore présents
    present = []
    for mid in members_invited:
        m = g.get_member(mid)
        if m:
            present.append(m.mention)

    # Récupérer les invitations actives du membre sur le serveur
    active_invites = []
    try:
        all_invites = await g.invites()
        active_invites = [inv for inv in all_invites if inv.inviter and inv.inviter.id == target.id]
    except discord.Forbidden:
        pass

    e = discord.Embed(
        title=f"📨 Invitations de {target.display_name}",
        color=0x5865F2,
        timestamp=datetime.now(timezone.utc)
    )
    e.set_thumbnail(url=target.display_avatar.url)
    e.add_field(name="✅ Invites totales",    value=str(total_inv),  inline=True)
    e.add_field(name="📤 Membres partis",     value=str(total_left), inline=True)
    e.add_field(name="📊 Net (restants)",      value=str(net),        inline=True)

    if present:
        txt = " ".join(present[:20])
        if len(present) > 20:
            txt += f" … +{len(present)-20} autres"
        e.add_field(name=f"👥 Membres encore présents ({len(present)})", value=txt, inline=False)
    else:
        e.add_field(name="👥 Membres encore présents", value="Aucun", inline=False)

    if active_invites:
        inv_lines = []
        for inv in active_invites[:8]:
            max_uses_str = f"/{inv.max_uses}" if inv.max_uses else "/∞"
            inv_lines.append(f"`{inv.code}` — **{inv.uses}**{max_uses_str} utilisations")
        e.add_field(name=f"🔗 Liens actifs ({len(active_invites)})", value="\n".join(inv_lines), inline=False)

    e.set_footer(text=f"ID : {target.id} • {g.name}")
    await ctx.send(embed=e)

# ── Arrivées & départs ───────────────────────────────────────
@bot.event
async def on_invite_create(invite: discord.Invite):
    """Met à jour le cache quand une invitation est créée."""
    if invite.guild:
        if invite.guild.id not in invite_cache:
            invite_cache[invite.guild.id] = {}
        invite_cache[invite.guild.id][invite.code] = invite.uses or 0

@bot.event
async def on_invite_delete(invite: discord.Invite):
    """Retire l'invitation du cache quand elle est supprimée."""
    if invite.guild and invite.guild.id in invite_cache:
        invite_cache[invite.guild.id].pop(invite.code, None)

# ── Arrivées & départs ───────────────────────────────────────
@bot.event
async def on_member_join(member: discord.Member):  # noqa: F811
    guild = member.guild
    role_id = autorole_get(guild.id)
    if role_id:
        role = guild.get_role(role_id)
        if role:
            try:
                await member.add_roles(role, reason="Autorole automatique")
            except Exception:
                pass

    # ── Détection de l'inviteur ──────────────────────────────
    inviter      = None
    invite_code  = None
    old_cache    = invite_cache.get(guild.id, {})

    try:
        new_invites = await guild.invites()
        new_cache   = {inv.code: inv.uses for inv in new_invites}

        for inv in new_invites:
            old_uses = old_cache.get(inv.code, 0)
            if inv.uses > old_uses:
                inviter     = inv.inviter
                invite_code = inv.code
                break

        invite_cache[guild.id] = new_cache
    except Exception:
        pass

    # ── Mise à jour des stats invitations ────────────────────
    if inviter:
        gs = invite_stats.setdefault(guild.id, {})
        entry = gs.setdefault(inviter.id, {"invites": 0, "left": 0, "members": []})
        entry["invites"] += 1
        if member.id not in entry["members"]:
            entry["members"].append(member.id)

    # ── Log arrivée (logs général) ───────────────────────────
    e = discord.Embed(
        title="📥 Membre arrivé",
        description=f"{member.mention} a rejoint le serveur",
        color=0x00C851,
        timestamp=datetime.now(timezone.utc)
    )
    e.set_thumbnail(url=member.display_avatar.url)
    e.add_field(name="Compte créé le", value=member.created_at.strftime("%d/%m/%Y"), inline=True)
    if inviter:
        e.add_field(name="🔗 Invité par", value=f"{inviter.mention} (code `{invite_code}`)", inline=True)
        total = invite_stats.get(guild.id, {}).get(inviter.id, {}).get("invites", 1)
        e.add_field(name="📊 Total invites", value=str(total), inline=True)
    else:
        e.add_field(name="🔗 Invité par", value="Inconnu", inline=True)
    e.set_footer(text=f"ID : {member.id}")
    await send_log(guild, e)

    # ── Log dédié invitations ────────────────────────────────
    inv_ch_id = invite_logs_config.get(guild.id)
    if inv_ch_id:
        inv_ch = guild.get_channel(inv_ch_id)
        if inv_ch:
            stats = invite_stats.get(guild.id, {})
            if inviter:
                inv_entry = stats.get(inviter.id, {})
                total_inv  = inv_entry.get("invites", 1)
                total_left = inv_entry.get("left", 0)
                net        = total_inv - total_left
                ie = discord.Embed(
                    title="📨 Nouvelle invitation utilisée",
                    color=0x5865F2,
                    timestamp=datetime.now(timezone.utc)
                )
                ie.set_thumbnail(url=member.display_avatar.url)
                ie.add_field(name="👤 Membre arrivé",   value=f"{member.mention}\n`{member}` — ID `{member.id}`",                            inline=False)
                ie.add_field(name="🔗 Invité par",      value=f"{inviter.mention}\n`{inviter}` — ID `{inviter.id}`",                         inline=True)
                ie.add_field(name="🎟️ Code utilisé",    value=f"`{invite_code}`",                                                            inline=True)
                ie.add_field(name="📅 Compte créé",     value=member.created_at.strftime("%d/%m/%Y"),                                        inline=True)
                ie.add_field(name="✅ Total invites",   value=str(total_inv),  inline=True)
                ie.add_field(name="📤 Membres partis",  value=str(total_left), inline=True)
                ie.add_field(name="📊 Net (restants)",  value=str(net),        inline=True)
                ie.set_footer(text=f"Serveur : {guild.name} • {guild.member_count} membres")
            else:
                ie = discord.Embed(
                    title="📨 Nouveau membre — invitation inconnue",
                    description=f"{member.mention} a rejoint mais l'invitation n'a pas pu être détectée.",
                    color=0x888888,
                    timestamp=datetime.now(timezone.utc)
                )
                ie.set_thumbnail(url=member.display_avatar.url)
                ie.add_field(name="👤 Membre",      value=f"`{member}` — ID `{member.id}`",       inline=True)
                ie.add_field(name="📅 Compte créé", value=member.created_at.strftime("%d/%m/%Y"), inline=True)
                ie.set_footer(text=f"Serveur : {guild.name} • {guild.member_count} membres")
            await inv_ch.send(embed=ie)

    # ── Message de bienvenue ─────────────────────────────────
    wcfg = welcome_get(guild.id)
    if wcfg.get("enabled", False) and wcfg.get("channel_id"):
        wch = guild.get_channel(wcfg["channel_id"])
        if wch:
            msg_template = wcfg.get("message", DEFAULT_WELCOME_MSG)
            msg_text     = format_wg_message(msg_template, member)

            # Embed de bienvenue
            we = discord.Embed(
                description=msg_text,
                color=wcfg.get("color", 0x57F289),
                timestamp=datetime.now(timezone.utc)
            )
            we.set_author(name=str(member), icon_url=member.display_avatar.url)
            we.set_thumbnail(url=member.display_avatar.url)
            we.set_footer(text=f"{guild.name} • {guild.member_count} membres")
            try:
                await wch.send(embed=we)
            except Exception:
                pass

@bot.event
async def on_member_remove(member: discord.Member):
    # ── Mise à jour stats invites (départ) ───────────────────
    guild = member.guild
    gs = invite_stats.get(guild.id, {})
    for entry in gs.values():
        if member.id in entry.get("members", []):
            entry["left"] = entry.get("left", 0) + 1
            break

    # ── Log départ ───────────────────────────────────────────
    e = discord.Embed(
        title="📤 Membre parti",
        description=f"**{member}** a quitté le serveur",
        color=0xFF4444,
        timestamp=datetime.now(timezone.utc)
    )
    e.set_thumbnail(url=member.display_avatar.url)
    roles = [r.mention for r in member.roles if not r.is_default()]
    e.add_field(name="Rôles", value=" ".join(roles) if roles else "Aucun", inline=False)
    e.set_footer(text=f"ID : {member.id}")
    await send_log(guild, e)

    # ── Log dédié invitations (départ) ───────────────────────
    inv_ch_id = invite_logs_config.get(guild.id)
    if inv_ch_id:
        inv_ch = guild.get_channel(inv_ch_id)
        if inv_ch:
            # Trouver qui avait invité ce membre
            inviter_found = None
            gs = invite_stats.get(guild.id, {})
            for inv_id, entry in gs.items():
                if member.id in entry.get("members", []):
                    inviter_found = guild.get_member(inv_id)
                    inv_entry     = entry
                    break
            ie = discord.Embed(
                title="📤 Membre parti",
                color=0xFF4444,
                timestamp=datetime.now(timezone.utc)
            )
            ie.set_thumbnail(url=member.display_avatar.url)
            ie.add_field(name="👤 Membre parti",   value=f"`{member}` — ID `{member.id}`", inline=False)
            if inviter_found:
                total_inv  = inv_entry.get("invites", 0)
                total_left = inv_entry.get("left", 0)
                net        = total_inv - total_left
                ie.add_field(name="🔗 Avait été invité par", value=inviter_found.mention, inline=True)
                ie.add_field(name="✅ Invites de l'inviteur", value=str(total_inv),        inline=True)
                ie.add_field(name="📊 Net restants",          value=str(net),              inline=True)
            else:
                ie.add_field(name="🔗 Inviteur", value="Inconnu", inline=True)
            ie.set_footer(text=f"Serveur : {guild.name} • {guild.member_count} membres")
            await inv_ch.send(embed=ie)

    # ── Message d'au revoir ──────────────────────────────────
    gcfg = goodbye_get(guild.id)
    if gcfg.get("enabled", False) and gcfg.get("channel_id"):
        gch = guild.get_channel(gcfg["channel_id"])
        if gch:
            msg_template = gcfg.get("message", DEFAULT_GOODBYE_MSG)
            msg_text     = format_wg_message(msg_template, member)

            ge = discord.Embed(
                description=msg_text,
                color=gcfg.get("color", 0xFF4444),
                timestamp=datetime.now(timezone.utc)
            )
            ge.set_author(name=str(member), icon_url=member.display_avatar.url)
            ge.set_thumbnail(url=member.display_avatar.url)
            ge.set_footer(text=f"{guild.name} • {guild.member_count} membres")
            try:
                await gch.send(embed=ge)
            except Exception:
                pass

# ── Messages supprimés / édités ──────────────────────────────
@bot.event
async def on_message_delete(message: discord.Message):
    if not message.guild or message.author.bot:
        return
    e = discord.Embed(
        title="🗑️ Message supprimé",
        description=f"Dans {message.channel.mention} par {message.author.mention}",
        color=0xFF6600,
        timestamp=datetime.now(timezone.utc)
    )
    e.add_field(name="Contenu", value=message.content[:1000] if message.content else "*Aucun texte*", inline=False)
    e.set_footer(text=f"ID auteur : {message.author.id}")
    await send_log(message.guild, e)

@bot.event
async def on_message_edit(before: discord.Message, after: discord.Message):
    if not before.guild or before.author.bot or before.content == after.content:
        return
    e = discord.Embed(
        title="✏️ Message édité",
        description=f"Dans {before.channel.mention} par {before.author.mention} — [Voir]({after.jump_url})",
        color=0xFFAA00,
        timestamp=datetime.now(timezone.utc)
    )
    e.add_field(name="Avant", value=before.content[:500] if before.content else "*vide*", inline=False)
    e.add_field(name="Après", value=after.content[:500] if after.content else "*vide*", inline=False)
    e.set_footer(text=f"ID auteur : {before.author.id}")
    await send_log(before.guild, e)

# ── Rôles ajoutés / retirés ──────────────────────────────────
@bot.event
async def on_member_update(before: discord.Member, after: discord.Member):
    added   = [r for r in after.roles  if r not in before.roles]
    removed = [r for r in before.roles if r not in after.roles]
    if not added and not removed:
        return

    # Cherche qui a fait l'action dans l'audit log
    moderator = None
    try:
        await asyncio.sleep(0.8)  # petit délai pour que l'audit log soit à jour
        async for entry in after.guild.audit_logs(limit=5, action=discord.AuditLogAction.member_role_update):
            if entry.target.id == after.id:
                moderator = entry.user
                break
    except Exception:
        pass

    mod_str = (
        f"{moderator.mention}\n**{moderator.display_name}** (`{moderator}` · `{moderator.id}`)"
        if moderator else "Inconnu"
    )

    if added:
        e = discord.Embed(
            title="🟢 Rôle ajouté",
            color=0x00C851,
            timestamp=datetime.now(timezone.utc)
        )
        e.add_field(name="👤 Membre",      value=f"{after.mention}\n**{after.display_name}** · `{after.id}`", inline=True)
        e.add_field(name="🎭 Rôle ajouté", value=added[0].mention,  inline=True)
        e.add_field(name="🛡️ Par",         value=mod_str,            inline=False)
        await send_log(after.guild, e)
    if removed:
        e = discord.Embed(
            title="🔴 Rôle retiré",
            color=0xFF4444,
            timestamp=datetime.now(timezone.utc)
        )
        e.add_field(name="👤 Membre",       value=f"{after.mention}\n**{after.display_name}** · `{after.id}`", inline=True)
        e.add_field(name="🎭 Rôle retiré",  value=removed[0].mention, inline=True)
        e.add_field(name="🛡️ Par",          value=mod_str,             inline=False)
        await send_log(after.guild, e)

# ── Salons créés / supprimés ─────────────────────────────────
@bot.event
async def on_guild_channel_create(channel):
    moderator = None
    try:
        await asyncio.sleep(0.8)
        async for entry in channel.guild.audit_logs(limit=5, action=discord.AuditLogAction.channel_create):
            if entry.target.id == channel.id:
                moderator = entry.user
                break
    except Exception:
        pass
    mod_str = (
        f"{moderator.mention}\n**{moderator.display_name}** (`{moderator}` · `{moderator.id}`)"
        if moderator else "Inconnu"
    )
    e = discord.Embed(
        title="📁 Salon créé",
        color=0x00C851,
        timestamp=datetime.now(timezone.utc)
    )
    e.add_field(name="📍 Salon",  value=f"**{channel.name}** ({channel.type})", inline=True)
    e.add_field(name="🛡️ Par",   value=mod_str,                                 inline=False)
    await send_log(channel.guild, e)

@bot.event
async def on_guild_channel_delete(channel):
    moderator = None
    try:
        await asyncio.sleep(0.8)
        async for entry in channel.guild.audit_logs(limit=5, action=discord.AuditLogAction.channel_delete):
            if entry.target.id == channel.id:
                moderator = entry.user
                break
    except Exception:
        pass
    mod_str = (
        f"{moderator.mention}\n**{moderator.display_name}** (`{moderator}` · `{moderator.id}`)"
        if moderator else "Inconnu"
    )
    e = discord.Embed(
        title="🗑️ Salon supprimé",
        color=0xFF4444,
        timestamp=datetime.now(timezone.utc)
    )
    await send_log(channel.guild, e)

# ── Bans / unbans ────────────────────────────────────────────
@bot.event
async def on_member_ban(guild: discord.Guild, user: discord.User):
    e = discord.Embed(
        title="🔨 Membre banni",
        description=f"**{user}** a été banni",
        color=0xFF0000,
        timestamp=datetime.now(timezone.utc)
    )
    e.set_thumbnail(url=user.display_avatar.url)
    e.set_footer(text=f"ID : {user.id}")
    await send_log(guild, e)

@bot.event
async def on_member_unban(guild: discord.Guild, user: discord.User):
    e = discord.Embed(
        title="✅ Membre débanni",
        description=f"**{user}** a été débanni",
        color=0x00C851,
        timestamp=datetime.now(timezone.utc)
    )
    e.set_thumbnail(url=user.display_avatar.url)
    e.set_footer(text=f"ID : {user.id}")
    await send_log(guild, e)

@bot.event
async def on_command_error(ctx, error):
    if isinstance(error, commands.MissingPermissions):
        await ctx.send(embed=embed_error("Permission refusée."))
    elif isinstance(error, commands.MemberNotFound):
        await ctx.send(embed=embed_error("Membre introuvable."))
    elif isinstance(error, commands.MissingRequiredArgument):
        await ctx.send(embed=embed_error(f"Argument manquant : `{error.param.name}`"))
    else:
        print(f"[ERROR] {type(error).__name__}: {error}")

# ═══════════════════════════════════════════════════════════════
#  COMMANDES — JEUX / TRADE
# ═══════════════════════════════════════════════════════════════
@bot.command(name="trade")
async def cmd_trade(ctx):
    msg = await ctx.send("⏳ Récupération des valeurs sur MoonValues...")
    try:
        async with aiohttp.ClientSession() as s:
            items = await scrape_trade_values(s)
        if not items:
            return await msg.edit(content="", embed=embed_error("Aucune donnée. MoonValues hors ligne ?"))
        dates  = [i["date_added"] for i in items if i["date_added"] != "N/A"]
        latest = max(dates) if dates else "?"
        embeds = embed_trade(items, latest)
        await msg.delete()
        for e in embeds:
            await ctx.send(embed=e)
    except Exception as ex:
        await msg.edit(content="", embed=embed_error(f"Impossible de scraper MoonValues.\n`{ex}`"))

@bot.command(name="update")
async def cmd_update(ctx):
    msg = await ctx.send("⏳ Récupération depuis l'API Roblox...")
    try:
        async with aiohttp.ClientSession() as s:
            uid       = await get_universe_id(s)
            game_info = await get_game_info(s, uid)
            logs      = await get_update_log(s)
        await msg.edit(content="", embed=embed_update(game_info, logs))
    except Exception as ex:
        await msg.edit(content="", embed=embed_error(f"Erreur API Roblox.\n`{ex}`"))

# ═══════════════════════════════════════════════════════════════
#  COMMANDES — AUTOROLE
# ═══════════════════════════════════════════════════════════════
@bot.group(name="autorole", invoke_without_command=True)
async def cmd_autorole(ctx):
    role_id = autorole_get(ctx.guild.id)
    if not role_id:
        return await ctx.send(embed=discord.Embed(
            title="🤖  Autorole — Désactivé",
            description="`.autorole set <rôle>` | `.autorole remove` | `.autorole status`",
            color=0x888888
        ))
    role = ctx.guild.get_role(role_id)
    name = role.mention if role else f"ID {role_id}"
    await ctx.send(embed=discord.Embed(
        title="🤖  Autorole — Actif",
        description=f"Rôle actuel : {name}",
        color=0x00FF88
    ))

@cmd_autorole.command(name="set")
async def cmd_autorole_set(ctx, *, role_name: str):
    if not ctx.author.guild_permissions.manage_roles and not await bot.is_owner(ctx.author):
        return await ctx.send(embed=embed_error("Tu n'as pas la permission `manage_roles`."))
    role = discord.utils.get(ctx.guild.roles, name=role_name)
    if not role and ctx.message.role_mentions:
        role = ctx.message.role_mentions[0]
    if not role:
        return await ctx.send(embed=embed_error(f"Rôle `{role_name}` introuvable."))
    if role >= ctx.guild.me.top_role:
        return await ctx.send(embed=embed_error("Ce rôle est au-dessus de mon rôle, je ne peux pas l'attribuer."))
    autorole_set(ctx.guild.id, role.id)
    await ctx.send(embed=embed_success(f"✅ Autorole configuré : {role.mention}\n*Sauvegardé — survivra aux redémarrages.*"))

@cmd_autorole.command(name="remove")
async def cmd_autorole_remove(ctx):
    if not ctx.author.guild_permissions.manage_roles and not await bot.is_owner(ctx.author):
        return await ctx.send(embed=embed_error("Tu n'as pas la permission `manage_roles`."))
    if not autorole_get(ctx.guild.id):
        return await ctx.send(embed=embed_error("Aucun autorole configuré."))
    autorole_del(ctx.guild.id)
    await ctx.send(embed=embed_success("Autorole désactivé."))

@cmd_autorole.command(name="status")
async def cmd_autorole_status(ctx):
    role_id = autorole_get(ctx.guild.id)
    if not role_id:
        return await ctx.send(embed=discord.Embed(description="⚪ Aucun autorole configuré.", color=0x888888))
    role = ctx.guild.get_role(role_id)
    if not role:
        autorole_del(ctx.guild.id)
        return await ctx.send(embed=embed_error("Le rôle n'existe plus, autorole supprimé."))
    e = discord.Embed(title="🤖  Autorole — Statut", color=0x00FF88)
    e.add_field(name="Rôle",    value=role.mention,           inline=True)
    e.add_field(name="ID",      value=str(role.id),           inline=True)
    e.add_field(name="Membres", value=str(len(role.members)), inline=True)
    e.set_footer(text="💾 Sauvegardé — survivra aux redémarrages")
    await ctx.send(embed=e)

# ═══════════════════════════════════════════════════════════════
#  COMMANDES — TICKETS
# ═══════════════════════════════════════════════════════════════
@bot.group(name="ticket", aliases=["t", "tkt"], invoke_without_command=True)
async def cmd_ticket(ctx):
    cfg     = ticket_config.get(ctx.guild.id, {})
    cat_id  = cfg.get("category_id")
    logs_id = cfg.get("logs_id")
    sup_id  = cfg.get("support_role_id")
    cat     = ctx.guild.get_channel(cat_id)  if cat_id  else None
    logs    = ctx.guild.get_channel(logs_id) if logs_id else None
    sup     = ctx.guild.get_role(sup_id)     if sup_id  else None
    open_count = sum(1 for i in active_tickets.values() if i["guild_id"] == ctx.guild.id)

    e = discord.Embed(title="🎫  Système de Tickets — Config actuelle", color=0x5865F2)
    e.add_field(name="📂 Catégorie",    value=cat.mention  if cat  else "Non définie",  inline=True)
    e.add_field(name="📋 Logs",         value=logs.mention if logs else "Non définis",   inline=True)
    e.add_field(name="🛡️ Rôle support", value=sup.mention  if sup  else "Non défini",   inline=True)
    e.add_field(name="🎫 Tickets ouverts", value=str(open_count), inline=True)
    e.add_field(name="📊 Total créés",  value=str(ticket_counter.get(ctx.guild.id, 0)), inline=True)
    e.add_field(name="\u200b", value="\u200b", inline=True)
    e.add_field(name="⚙️ Configuration", inline=False, value=(
        "`.ticket setup` — Assistant de configuration\n"
        "`.ticket panel` — Envoie le panneau dans ce salon\n"
        "`.ticket list` — Liste les tickets ouverts"
    ))
    await ctx.send(embed=e)

# ── Setup ─────────────────────────────────────────────────────
@cmd_ticket.command(name="setup")
# permission: administrator (owner bypass enabled)
async def cmd_ticket_setup(ctx):
    """Configure le système de tickets en 3 étapes."""
    def check_msg(m):
        return m.author == ctx.author and m.channel == ctx.channel

    e = discord.Embed(
        title="🎫  Configuration des Tickets — Étape 1/3",
        description=(
            "**Catégorie des tickets**\n\n"
            "Mentionne ou écris le nom de la catégorie où seront créés les tickets.\n"
            "Exemple : `TICKETS` ou `🎫 SUPPORT`\n\n"
            "*Réponds dans les 60 secondes ou tape `annuler`.*"
        ),
        color=0x5865F2
    )
    await ctx.send(embed=e)

    try:
        msg = await bot.wait_for("message", check=check_msg, timeout=60)
    except Exception:
        return await ctx.send(embed=embed_error("Temps écoulé. Configuration annulée."))
    if msg.content.lower() == "annuler":
        return await ctx.send(embed=embed_success("Configuration annulée."))

    cat = (msg.channel_mentions[0].category if msg.channel_mentions
           else discord.utils.find(lambda c: msg.content.lower() in c.name.lower()
                                   and isinstance(c, discord.CategoryChannel), ctx.guild.channels))
    if not cat:
        cat = discord.utils.find(lambda c: isinstance(c, discord.CategoryChannel)
                                  and msg.content.lower() in c.name.lower(), ctx.guild.categories)
    if not cat:
        return await ctx.send(embed=embed_error(f"Catégorie `{msg.content}` introuvable."))

    # Étape 2 : Salon logs
    e2 = discord.Embed(
        title="🎫  Configuration des Tickets — Étape 2/3",
        description=(
            "**Salon des logs de tickets**\n\n"
            "Mentionne le salon où seront envoyés les transcripts à la fermeture.\n"
            "Exemple : `#logs-tickets`"
        ),
        color=0x5865F2
    )
    await ctx.send(embed=e2)
    try:
        msg2 = await bot.wait_for("message", check=check_msg, timeout=60)
    except Exception:
        return await ctx.send(embed=embed_error("Temps écoulé. Configuration annulée."))
    if msg2.content.lower() == "annuler":
        return await ctx.send(embed=embed_success("Configuration annulée."))

    logs_ch = msg2.channel_mentions[0] if msg2.channel_mentions else \
              discord.utils.get(ctx.guild.text_channels, name=msg2.content.lstrip("#"))
    if not logs_ch:
        return await ctx.send(embed=embed_error(f"Salon `{msg2.content}` introuvable."))

    # Étape 3 : Rôle support
    e3 = discord.Embed(
        title="🎫  Configuration des Tickets — Étape 3/3",
        description=(
            "**Rôle du staff support**\n\n"
            "Mentionne ou écris le nom du rôle qui peut voir et gérer les tickets.\n"
            "Exemple : `@Modérateur` ou `Support`"
        ),
        color=0x5865F2
    )
    await ctx.send(embed=e3)
    try:
        msg3 = await bot.wait_for("message", check=check_msg, timeout=60)
    except Exception:
        return await ctx.send(embed=embed_error("Temps écoulé. Configuration annulée."))
    if msg3.content.lower() == "annuler":
        return await ctx.send(embed=embed_success("Configuration annulée."))

    support_role = msg3.role_mentions[0] if msg3.role_mentions else \
                   discord.utils.get(ctx.guild.roles, name=msg3.content.lstrip("@"))
    if not support_role:
        return await ctx.send(embed=embed_error(f"Rôle `{msg3.content}` introuvable."))

    # Sauvegarde
    ticket_config[ctx.guild.id] = {
        "category_id":    cat.id,
        "logs_id":        logs_ch.id,
        "support_role_id": support_role.id,
    }

    e_done = discord.Embed(
        title="✅  Tickets configurés !",
        description=(
            f"**📂 Catégorie :** {cat.mention}\n"
            f"**📋 Logs :** {logs_ch.mention}\n"
            f"**🛡️ Support :** {support_role.mention}\n\n"
            "Utilise `.ticket panel` pour envoyer le panneau de tickets."
        ),
        color=0x00FF88,
        timestamp=datetime.now(timezone.utc)
    )
    await ctx.send(embed=e_done)

# ── Panel ─────────────────────────────────────────────────────
@cmd_ticket.command(name="panel")
# permission: manage_channels (owner bypass enabled)
async def cmd_ticket_panel(ctx, *, titre: str = ""):
    """Envoie le panneau interactif dans le salon actuel."""
    cfg         = ticket_config.get(ctx.guild.id, {})
    support_rid = cfg.get("support_role_id")
    support_str = ""
    if support_rid:
        sr = ctx.guild.get_role(support_rid)
        if sr:
            support_str = f"\nNotre équipe **{sr.name}** te répondra rapidement."

    title   = titre or "🎫  Support & Aide"
    e = discord.Embed(
        title=title,
        description=(
            "Besoin d'aide, d'un trade ou tu as un problème ?\n"
            f"Clique sur le bouton ci-dessous pour ouvrir un ticket privé.{support_str}\n\n"
            "━━━━━━━━━━━━━━━━━━━━━━━\n"
            "• Un seul ticket actif par membre\n"
            "• Sois précis dans ta demande\n"
            "• Le staff te répondra dès que possible\n"
            "━━━━━━━━━━━━━━━━━━━━━━━"
        ),
        color=0x5865F2,
        timestamp=datetime.now(timezone.utc)
    )
    e.set_footer(text=ctx.guild.name)
    if ctx.guild.icon:
        e.set_thumbnail(url=ctx.guild.icon.url)

    await ctx.message.delete()
    await ctx.send(embed=e, view=TicketPanelView())

# ── List ──────────────────────────────────────────────────────
@cmd_ticket.command(name="list")
# permission: manage_channels (owner bypass enabled)
async def cmd_ticket_list(ctx):
    """Liste tous les tickets ouverts sur le serveur."""
    tickets = {k: v for k, v in active_tickets.items() if v["guild_id"] == ctx.guild.id}
    if not tickets:
        return await ctx.send(embed=embed_success("Aucun ticket ouvert actuellement."))

    e = discord.Embed(
        title=f"🎫  Tickets ouverts ({len(tickets)})",
        color=0x5865F2,
        timestamp=datetime.now(timezone.utc)
    )
    for ch_id, info in tickets.items():
        ch      = ctx.guild.get_channel(ch_id)
        user    = ctx.guild.get_member(info["user_id"])
        claimed = ctx.guild.get_member(info["claimed_by"]) if info.get("claimed_by") else None
        _, p_label = PRIORITY_COLORS.get(info.get("priority","low"), PRIORITY_COLORS["low"])
        e.add_field(
            name=f"#{info['number']:04d} — {ch.name if ch else 'Salon supprimé'}",
            value=(
                f"👤 {user.mention if user else 'Inconnu'}\n"
                f"✋ {claimed.mention if claimed else 'Non claim'}\n"
                f"⚡ {p_label} | 📅 {info.get('created_at','?')}"
            ),
            inline=True
        )
    await ctx.send(embed=e)

# ── Close (commande) ──────────────────────────────────────────
@cmd_ticket.command(name="close")
async def cmd_ticket_close(ctx):
    """Ferme le ticket actuel."""
    if ctx.channel.id not in active_tickets:
        return await ctx.send(embed=embed_error("Ce salon n'est pas un ticket actif."))
    ticket_info = active_tickets[ctx.channel.id]
    cfg         = ticket_config.get(ctx.guild.id, {})
    support_rid = cfg.get("support_role_id")
    is_support  = (
        ctx.author.guild_permissions.manage_channels
        or (support_rid and any(r.id == support_rid for r in ctx.author.roles))
        or ctx.author.id == ticket_info["user_id"]
    )
    if not is_support:
        return await ctx.send(embed=embed_error("Tu n'as pas la permission de fermer ce ticket."))

    e = discord.Embed(description="🔒 Fermeture du ticket en cours...", color=0xFF4500)
    await ctx.send(embed=e)
    await send_transcript_to_logs(ctx.guild, ticket_info, ctx.channel, ctx.author)
    del active_tickets[ctx.channel.id]
    await ctx.channel.delete(reason=f"Ticket fermé par {ctx.author}")

# ── Add user ──────────────────────────────────────────────────
@cmd_ticket.command(name="add")
# permission: manage_channels (owner bypass enabled)
async def cmd_ticket_add(ctx, member: discord.Member):
    """Ajoute un membre au ticket actuel."""
    if ctx.channel.id not in active_tickets:
        return await ctx.send(embed=embed_error("Ce salon n'est pas un ticket actif."))
    await ctx.channel.set_permissions(member,
        read_messages=True, send_messages=True, embed_links=True, attach_files=True
    )
    await ctx.send(embed=embed_success(f"{member.mention} ajouté au ticket."))

# ── Remove user ───────────────────────────────────────────────
@cmd_ticket.command(name="remove")
# permission: manage_channels (owner bypass enabled)
async def cmd_ticket_remove(ctx, member: discord.Member):
    """Retire un membre du ticket actuel."""
    if ctx.channel.id not in active_tickets:
        return await ctx.send(embed=embed_error("Ce salon n'est pas un ticket actif."))
    info = active_tickets[ctx.channel.id]
    if member.id == info["user_id"]:
        return await ctx.send(embed=embed_error("Tu ne peux pas retirer le créateur du ticket."))
    await ctx.channel.set_permissions(member, overwrite=None)
    await ctx.send(embed=embed_success(f"{member.mention} retiré du ticket."))

# ── Claim ─────────────────────────────────────────────────────
@cmd_ticket.command(name="claim")
# permission: manage_channels (owner bypass enabled)
async def cmd_ticket_claim(ctx):
    """Prend en charge le ticket actuel."""
    if ctx.channel.id not in active_tickets:
        return await ctx.send(embed=embed_error("Ce salon n'est pas un ticket actif."))
    info = active_tickets[ctx.channel.id]
    if info.get("claimed_by"):
        claimer = ctx.guild.get_member(info["claimed_by"])
        name    = claimer.mention if claimer else "quelqu'un"
        return await ctx.send(embed=embed_error(f"Déjà pris en charge par {name}."))
    info["claimed_by"] = ctx.author.id
    await ctx.send(embed=discord.Embed(
        description=f"✋ {ctx.author.mention} prend en charge ce ticket !",
        color=0x57F289
    ))

# ── Unclaim ───────────────────────────────────────────────────
@cmd_ticket.command(name="unclaim")
# permission: manage_channels (owner bypass enabled)
async def cmd_ticket_unclaim(ctx):
    """Libère le ticket (retire le claim)."""
    if ctx.channel.id not in active_tickets:
        return await ctx.send(embed=embed_error("Ce salon n'est pas un ticket actif."))
    info = active_tickets[ctx.channel.id]
    info["claimed_by"] = None
    await ctx.send(embed=embed_success("Ticket libéré."))

# ── Priority ──────────────────────────────────────────────────
@cmd_ticket.command(name="priority")
# permission: manage_channels (owner bypass enabled)
async def cmd_ticket_priority(ctx, level: str = ""):
    """Change la priorité : low | medium | high"""
    if ctx.channel.id not in active_tickets:
        return await ctx.send(embed=embed_error("Ce salon n'est pas un ticket actif."))
    level = level.lower()
    if level not in PRIORITY_COLORS:
        return await ctx.send(embed=embed_error("Priorité invalide. Utilise : `low`, `medium`, `high`"))
    info = active_tickets[ctx.channel.id]
    info["priority"] = level
    p_color, p_label = PRIORITY_COLORS[level]
    e = discord.Embed(
        description=f"⚡ Priorité du ticket définie à **{p_label}**",
        color=p_color
    )
    await ctx.send(embed=e)

# ── Rename ────────────────────────────────────────────────────
@cmd_ticket.command(name="rename")
# permission: manage_channels (owner bypass enabled)
async def cmd_ticket_rename(ctx, *, new_name: str):
    """Renomme le salon du ticket actuel."""
    if ctx.channel.id not in active_tickets:
        return await ctx.send(embed=embed_error("Ce salon n'est pas un ticket actif."))
    clean = new_name.lower().replace(" ", "-")[:50]
    await ctx.channel.edit(name=f"🎫・{clean}")
    await ctx.send(embed=embed_success(f"Ticket renommé en `🎫・{clean}`."))

# ── Transcript (commande) ─────────────────────────────────────
@cmd_ticket.command(name="transcript")
# permission: manage_channels (owner bypass enabled)
async def cmd_ticket_transcript(ctx):
    """Exporte le transcript du ticket actuel."""
    if ctx.channel.id not in active_tickets:
        return await ctx.send(embed=embed_error("Ce salon n'est pas un ticket actif."))
    msg = await ctx.send("⏳ Génération du transcript...")
    buf  = await generate_transcript(ctx.channel)
    num  = active_tickets[ctx.channel.id].get("number", 0)
    file = discord.File(buf, filename=f"transcript-ticket-{num:04d}.txt")
    await msg.delete()
    await ctx.send(file=file)

# ═══════════════════════════════════════════════════════════════
#  COMMANDES — RÔLES
# ═══════════════════════════════════════════════════════════════
# ═══════════════════════════════════════════════════════════════
#  RÔLES AUTORISÉS À UTILISER +addrole / +delrole
#  Mets ici les noms exacts des rôles qui peuvent utiliser ces commandes
# ═══════════════════════════════════════════════════════════════
ADDROLE_ALLOWED_ROLES = [".addrole", ".delrole"]

def has_addrole_permission(member: discord.Member) -> bool:
    """Réservé aux membres avec le rôle +addrole ou +delrole (ou administrateur)."""
    allowed = set(ADDROLE_ALLOWED_ROLES)
    return (
        member.guild_permissions.administrator
        or any(r.name in allowed for r in member.roles)
    )

def _top_role_pos(member: discord.Member) -> int:
    """Position du rôle le plus haut d'un membre (hors @everyone)."""
    roles = [r for r in member.roles if r.name != "@everyone"]
    return max((r.position for r in roles), default=0)

@bot.command(name="addrole")
@commands.has_permissions(manage_roles=True)
async def cmd_addrole(ctx, member: discord.Member, role: discord.Role):
    """
    Ajoute un rôle à un membre.
    - Réservé aux rôles dans ADDROLE_ALLOWED_ROLES (ou admin).
    - On ne peut PAS donner un rôle qui est AU-DESSUS de son propre rôle le plus haut.
    """
    if not has_addrole_permission(ctx.author) and not await bot.is_owner(ctx.author):
        return await ctx.send(embed=embed_error("Tu n'as pas un rôle autorisé pour utiliser `.addrole`."))
    # Hiérarchie : ne peut pas donner un rôle >= son top rôle (sauf admin/owner)
    if not ctx.author.guild_permissions.administrator and not await bot.is_owner(ctx.author):
        if role.position >= _top_role_pos(ctx.author):
            return await ctx.send(embed=embed_error(
                f"Tu ne peux pas donner le rôle **{role.name}** car il est au-dessus ou égal à ton rôle le plus haut."
            ))
    # Le bot non plus ne peut pas donner un rôle au-dessus de lui
    if role >= ctx.guild.me.top_role:
        return await ctx.send(embed=embed_error("Ce rôle est au-dessus de mon rôle, je ne peux pas l'attribuer."))
    if role in member.roles:
        return await ctx.send(embed=embed_error(f"{member.mention} a déjà le rôle **{role.name}**."))
    await member.add_roles(role, reason=f"Ajouté par {ctx.author} via +addrole")
    e = discord.Embed(
        title="✅  Rôle ajouté",
        description=f"**{role.name}** → {member.mention}",
        color=role.color or discord.Color.green()
    )
    e.set_footer(text=f"Par {ctx.author}")
    await ctx.send(embed=e)
    await send_log(ctx.guild, discord.Embed(
        title="🎭  Rôle ajouté",
        description=f"{ctx.author.mention} a ajouté **{role.name}** à {member.mention}",
        color=0x00FF88, timestamp=datetime.now(timezone.utc)
    ))

@bot.command(name="delrole")
@commands.has_permissions(manage_roles=True)
async def cmd_delrole(ctx, member: discord.Member, role: discord.Role):
    """
    Retire un rôle à un membre.
    - Réservé aux rôles dans ADDROLE_ALLOWED_ROLES (ou admin).
    - On ne peut PAS retirer un rôle qui est AU-DESSUS de son propre rôle le plus haut.
    """
    if not has_addrole_permission(ctx.author) and not await bot.is_owner(ctx.author):
        return await ctx.send(embed=embed_error("Tu n'as pas un rôle autorisé pour utiliser `.delrole`."))
    # Hiérarchie : ne peut pas retirer un rôle >= son top rôle (sauf admin/owner)
    if not ctx.author.guild_permissions.administrator and not await bot.is_owner(ctx.author):
        if role.position >= _top_role_pos(ctx.author):
            return await ctx.send(embed=embed_error(
                f"Tu ne peux pas retirer le rôle **{role.name}** car il est au-dessus ou égal à ton rôle le plus haut."
            ))
    if role >= ctx.guild.me.top_role:
        return await ctx.send(embed=embed_error("Ce rôle est au-dessus de mon rôle, je ne peux pas le retirer."))
    if role not in member.roles:
        return await ctx.send(embed=embed_error(f"{member.mention} n'a pas le rôle **{role.name}**."))
    await member.remove_roles(role, reason=f"Retiré par {ctx.author} via +delrole")
    e = discord.Embed(
        title="🗑️  Rôle retiré",
        description=f"**{role.name}** retiré de {member.mention}",
        color=0xFF6B35
    )
    e.set_footer(text=f"Par {ctx.author}")
    await ctx.send(embed=e)
    await send_log(ctx.guild, discord.Embed(
        title="🎭  Rôle retiré",
        description=f"{ctx.author.mention} a retiré **{role.name}** de {member.mention}",
        color=0xFF6B35, timestamp=datetime.now(timezone.utc)
    ))
@bot.command(name="createrole")
@commands.has_permissions(manage_roles=True)
# permission: manage_roles (owner bypass enabled)
async def cmd_createrole(ctx, *, role_name: str):
    if discord.utils.get(ctx.guild.roles, name=role_name):
        return await ctx.send(embed=embed_error(f"Le rôle `{role_name}` existe déjà."))
    role = await ctx.guild.create_role(name=role_name, reason=f"Créé par {ctx.author}")
    await ctx.send(embed=embed_success(f"Rôle **{role.name}** créé."))

@bot.command(name="deleterole")
async def cmd_deleterole(ctx, *, role_name: str):
    is_owner = (ctx.author.id == OWNER_ID)
    if not is_owner and not ctx.author.guild_permissions.manage_roles:
        return await ctx.send(embed=embed_error("Tu n'as pas la permission de supprimer des rôles."))
    role = discord.utils.get(ctx.guild.roles, name=role_name)
    if not role:
        return await ctx.send(embed=embed_error(f"Rôle `{role_name}` introuvable."))
    await role.delete(reason=f"Supprimé par {ctx.author}")
    await ctx.send(embed=embed_success(f"Rôle **{role_name}** supprimé."))

@bot.command(name="listroles")
async def cmd_listroles(ctx):
    roles = [r for r in ctx.guild.roles if r.name != "@everyone"]
    if not roles:
        return await ctx.send(embed=embed_error("Aucun rôle."))
    chunks = [roles[i:i+20] for i in range(0, len(roles), 20)]
    for i, chunk in enumerate(chunks):
        e = discord.Embed(
            title=f"📋  Rôles ({len(roles)} total)" if i == 0 else "\u200b",
            description="\n".join(r.mention for r in reversed(chunk)),
            color=0x5865F2
        )
        await ctx.send(embed=e)

@bot.command(name="roleinfo")
async def cmd_roleinfo(ctx, *, role_name: str):
    role = discord.utils.get(ctx.guild.roles, name=role_name)
    if not role:
        return await ctx.send(embed=embed_error(f"Rôle `{role_name}` introuvable."))
    e = discord.Embed(title=f"ℹ️  Rôle : {role.name}", color=role.color)
    e.add_field(name="ID",           value=str(role.id),                          inline=True)
    e.add_field(name="Couleur",      value=str(role.color),                       inline=True)
    e.add_field(name="Membres",      value=str(len(role.members)),                inline=True)
    e.add_field(name="Mentionnable", value="Oui" if role.mentionable else "Non",  inline=True)
    e.add_field(name="Hoisted",      value="Oui" if role.hoist else "Non",        inline=True)
    e.add_field(name="Créé le",      value=role.created_at.strftime("%d/%m/%Y"),  inline=True)
    await ctx.send(embed=e)

# ═══════════════════════════════════════════════════════════════
#  COMMANDES — MODÉRATION
# ═══════════════════════════════════════════════════════════════
@bot.command(name="kick")
async def cmd_kick(ctx, member: discord.Member, *, reason: str = "Aucune raison"):
    is_owner = await bot.is_owner(ctx.author)
    if not is_owner and not ctx.author.guild_permissions.kick_members:
        return await ctx.send(embed=embed_error("Tu n'as pas la permission `kick_members`."))
    if member.top_role >= ctx.author.top_role and not is_owner:
        return await ctx.send(embed=embed_error("Tu ne peux pas kick quelqu'un avec un rôle égal ou supérieur au tien."))
    if member == ctx.guild.owner:
        return await ctx.send(embed=embed_error("Impossible de kick le propriétaire du serveur."))
    try:
        await member.kick(reason=reason)
    except discord.Forbidden:
        return await ctx.send(embed=embed_error("Je n'ai pas les permissions pour kick ce membre."))
    e = discord.Embed(
        title="👢  Membre kické",
        description=f"**{member}** kické par {ctx.author.mention}\nRaison : {reason}",
        color=0xFF6B35, timestamp=datetime.now(timezone.utc)
    )
    e.set_thumbnail(url=member.display_avatar.url)
    e.set_footer(text=f"ID : {member.id}")
    await ctx.send(embed=e)
    log_e = discord.Embed(title="👢 [BOT] Kick", color=0xFF6B35, timestamp=datetime.now(timezone.utc))
    log_e.add_field(name="👤 Membre",  value=f"{member} (`{member.id}`)", inline=True)
    log_e.add_field(name="🛡️ Staff",   value=format_staff(ctx.author),    inline=True)
    log_e.add_field(name="📋 Raison",  value=reason,                       inline=False)
    log_e.set_footer(text=f"Salon : #{ctx.channel.name} • Par {ctx.author.display_name} ({ctx.author})")
    await send_log(ctx.guild, log_e)

@bot.command(name="ban")
async def cmd_ban(ctx, member: discord.Member, *, reason: str = "Aucune raison"):
    is_owner = await bot.is_owner(ctx.author)
    if not is_owner and not ctx.author.guild_permissions.ban_members:
        return await ctx.send(embed=embed_error("Tu n'as pas la permission `ban_members`."))
    if member.top_role >= ctx.author.top_role and not is_owner:
        return await ctx.send(embed=embed_error("Tu ne peux pas ban quelqu'un avec un rôle égal ou supérieur au tien."))
    if member == ctx.guild.owner:
        return await ctx.send(embed=embed_error("Impossible de ban le propriétaire du serveur."))
    try:
        await member.ban(reason=reason)
    except discord.Forbidden:
        return await ctx.send(embed=embed_error("Je n'ai pas les permissions pour ban ce membre."))
    e = discord.Embed(
        title="🔨  Membre banni",
        description=f"**{member}** banni par {ctx.author.mention}\nRaison : {reason}",
        color=0xFF0000, timestamp=datetime.now(timezone.utc)
    )
    e.set_thumbnail(url=member.display_avatar.url)
    e.set_footer(text=f"ID : {member.id}")
    await ctx.send(embed=e)
    log_e = discord.Embed(title="🔨 [BOT] Ban", color=0xFF0000, timestamp=datetime.now(timezone.utc))
    log_e.add_field(name="👤 Membre",  value=f"{member} (`{member.id}`)", inline=True)
    log_e.add_field(name="🛡️ Staff",   value=format_staff(ctx.author),    inline=True)
    log_e.add_field(name="📋 Raison",  value=reason,                       inline=False)
    log_e.set_footer(text=f"Salon : #{ctx.channel.name} • Par {ctx.author.display_name} ({ctx.author})")
    await send_log(ctx.guild, log_e)

@bot.command(name="unban")
@commands.has_permissions(ban_members=True)
async def cmd_unban(ctx, user_id: int):
    try:
        user = await bot.fetch_user(user_id)
        await ctx.guild.unban(user)
        await ctx.send(embed=embed_success(f"**{user}** débanni."))
        log_e = discord.Embed(title="✅ [BOT] Unban", color=0x00C851, timestamp=datetime.now(timezone.utc))
        log_e.add_field(name="👤 Membre",  value=f"{user} (`{user.id}`)", inline=True)
        log_e.add_field(name="🛡️ Staff",   value=format_staff(ctx.author), inline=True)
        log_e.set_footer(text=f"Salon : #{ctx.channel.name} • Par {ctx.author.display_name} ({ctx.author})")
        await send_log(ctx.guild, log_e)
    except discord.NotFound:
        await ctx.send(embed=embed_error("Utilisateur introuvable ou pas banni."))

@bot.command(name="banall", aliases=["massban", "ban-all"])
@commands.has_permissions(administrator=True)
@commands.bot_has_permissions(ban_members=True)
async def cmd_banall(ctx, *, raison: str = "Ban massif"):
    """Banne tous les membres qui ne sont pas admin. Réservé au propriétaire du serveur."""

    # Sécurité maximale : propriétaire du BOT uniquement
    is_bot_owner = await bot.is_owner(ctx.author)
    if not is_bot_owner:
        return await ctx.send(embed=embed_error(
            "❌ Seul le **propriétaire du bot** peut utiliser cette commande."
        ))

    # Confirmation obligatoire
    confirm_msg = await ctx.send(embed=discord.Embed(
        title="⚠️  Confirmation requise",
        description=(
            "Tu es sur le point de **bannir tous les membres non-admins** du serveur.\n\n"
            "Réponds `CONFIRMER` dans les 30 secondes pour continuer, ou ignore pour annuler."
        ),
        color=0xFF6600,
        timestamp=datetime.now(timezone.utc)
    ))

    def check(m):
        return m.author == ctx.author and m.channel == ctx.channel and m.content == "CONFIRMER"

    try:
        await bot.wait_for("message", check=check, timeout=30)
    except asyncio.TimeoutError:
        return await confirm_msg.edit(embed=discord.Embed(
            description="❌ Commande annulée (timeout).",
            color=0x95A5A6
        ))

    # Filtrer les cibles : ni admins, ni bots, ni le propriétaire, ni le bot lui-même
    targets = [
        m for m in ctx.guild.members
        if not m.guild_permissions.administrator
        and not m.bot
        and m != ctx.guild.owner
        and m != ctx.guild.me
    ]

    if not targets:
        return await ctx.send(embed=embed_success("Aucun membre à bannir (tous sont admins ou bots)."))

    progress = await ctx.send(embed=discord.Embed(
        title="🔨  Ban massif en cours...",
        description=(
            f"**{len(targets)}** membre(s) ciblé(s)\n\n"
            f"`0 / {len(targets)}` ████░░░░░░ 0%"
        ),
        color=0xFF0000,
        timestamp=datetime.now(timezone.utc)
    ))

    success = failed = 0
    for i, member in enumerate(targets, 1):
        try:
            await member.ban(reason=f"[BANALL] {raison} — par {ctx.author}")
            success += 1
        except Exception:
            failed += 1

        if i % 5 == 0 or i == len(targets):
            pct    = int(i / len(targets) * 100)
            filled = int(pct / 10)
            bar    = "█" * filled + "░" * (10 - filled)
            await progress.edit(embed=discord.Embed(
                title="🔨  Ban massif en cours...",
                description=(
                    f"**{len(targets)}** membre(s) ciblé(s)\n\n"
                    f"`{i} / {len(targets)}` {bar} {pct}%"
                ),
                color=0xFF0000,
                timestamp=datetime.now(timezone.utc)
            ))

    await progress.edit(embed=discord.Embed(
        title="✅  Ban massif terminé",
        description=(
            f"✅ Bannis : **{success}** membre(s)\n"
            + (f"❌ Échecs : **{failed}** membre(s)\n" if failed else "") +
            f"📋 Raison : {raison}"
        ),
        color=0xFF0000,
        timestamp=datetime.now(timezone.utc)
    ))

    log_e = discord.Embed(title="🔨 [BOT] Ban massif", color=0xFF0000, timestamp=datetime.now(timezone.utc))
    log_e.add_field(name="🛡️ Exécuté par", value=format_staff(ctx.author), inline=True)
    log_e.add_field(name="✅ Bannis",       value=str(success),             inline=True)
    log_e.add_field(name="📋 Raison",       value=raison,                   inline=False)
    log_e.set_footer(text=f"Serveur : {ctx.guild.name}")
    await send_log(ctx.guild, log_e)


@cmd_banall.error
async def cmd_banall_error(ctx, error):
    if isinstance(error, commands.MissingPermissions):
        await ctx.send(embed=embed_error("Tu as besoin de la permission **Administrateur**."))
    elif isinstance(error, commands.BotMissingPermissions):
        await ctx.send(embed=embed_error("Je n'ai pas la permission **Bannir des membres**."))


    muted = discord.utils.get(ctx.guild.roles, name="Muted")
    if not muted:
        muted = await ctx.guild.create_role(name="Muted")
        for ch in ctx.guild.channels:
            await ch.set_permissions(muted, send_messages=False, speak=False)
    await member.add_roles(muted, reason=reason)
    await ctx.send(embed=discord.Embed(
        title="🔇  Membre mute",
        description=f"{member.mention} mute par {ctx.author.mention}\nRaison : {reason}",
        color=0xFFA500
    ))
    log_e = discord.Embed(title="🔇 [BOT] Mute", color=0xFFA500, timestamp=datetime.now(timezone.utc))
    log_e.add_field(name="👤 Membre",  value=f"{member.mention} (`{member.id}`)", inline=True)
    log_e.add_field(name="🛡️ Staff",   value=format_staff(ctx.author),            inline=True)
    log_e.add_field(name="📋 Raison",  value=reason,                               inline=False)
    log_e.set_footer(text=f"Salon : #{ctx.channel.name} • Par {ctx.author.display_name} ({ctx.author})")
    await send_log(ctx.guild, log_e)

@bot.command(name="unmute")
@commands.has_permissions(manage_roles=True)
# permission: manage_roles (owner bypass enabled)
async def cmd_unmute(ctx, member: discord.Member):
    muted = discord.utils.get(ctx.guild.roles, name="Muted")
    if not muted or muted not in member.roles:
        return await ctx.send(embed=embed_error(f"{member.mention} n'est pas mute."))
    await member.remove_roles(muted)
    await ctx.send(embed=embed_success(f"{member.mention} unmute."))
    log_e = discord.Embed(title="🔊 [BOT] Unmute", color=0x00C851, timestamp=datetime.now(timezone.utc))
    log_e.add_field(name="👤 Membre",  value=f"{member.mention} (`{member.id}`)", inline=True)
    log_e.add_field(name="🛡️ Staff",   value=format_staff(ctx.author),            inline=True)
    log_e.set_footer(text=f"Salon : #{ctx.channel.name} • Par {ctx.author.display_name} ({ctx.author})")
    await send_log(ctx.guild, log_e)

@bot.command(name="clear")
@commands.has_permissions(manage_messages=True)
# permission: manage_messages (owner bypass enabled)
async def cmd_clear(ctx, amount: int = 10):
    amount  = min(amount, 100)
    deleted = await ctx.channel.purge(limit=amount + 1)
    m = await ctx.send(embed=embed_success(f"{len(deleted)-1} messages supprimés."))
    await m.delete(delay=4)
    log_e = discord.Embed(title="🧹 [BOT] Clear", color=0xFFA500, timestamp=datetime.now(timezone.utc))
    log_e.add_field(name="🗑️ Messages",  value=str(len(deleted)-1),         inline=True)
    log_e.add_field(name="📍 Salon",     value=ctx.channel.mention,          inline=True)
    log_e.add_field(name="🛡️ Staff",     value=format_staff(ctx.author),           inline=True)
    log_e.set_footer(text=f"Salon : #{ctx.channel.name} • Par {ctx.author.display_name} ({ctx.author})")
    await send_log(ctx.guild, log_e)

# ═══════════════════════════════════════════════════════════════
#  COMMANDES — INFOS
# ═══════════════════════════════════════════════════════════════
@bot.command(name="userinfo")
async def cmd_userinfo(ctx, member: discord.Member = None):
    member = member or ctx.author
    roles  = [r.mention for r in member.roles if r.name != "@everyone"]
    e = discord.Embed(title=f"👤  {member}", color=member.color, timestamp=datetime.now(timezone.utc))
    e.set_thumbnail(url=member.display_avatar.url)
    e.add_field(name="ID",           value=member.id,                              inline=True)
    e.add_field(name="Surnom",       value=member.nick or "Aucun",                 inline=True)
    e.add_field(name="Compte créé",  value=member.created_at.strftime("%d/%m/%Y"), inline=True)
    e.add_field(name="A rejoint le", value=member.joined_at.strftime("%d/%m/%Y"),  inline=True)
    e.add_field(name=f"Rôles ({len(roles)})", value=" ".join(roles) or "Aucun",   inline=False)
    await ctx.send(embed=e)

@bot.command(name="serverinfo")
async def cmd_serverinfo(ctx):
    g = ctx.guild
    e = discord.Embed(title=f"🏠  {g.name}", color=0x5865F2, timestamp=datetime.now(timezone.utc))
    if g.icon:
        e.set_thumbnail(url=g.icon.url)
    e.add_field(name="Membres",      value=g.member_count,                    inline=True)
    e.add_field(name="Salons",       value=len(g.channels),                   inline=True)
    e.add_field(name="Rôles",        value=len(g.roles),                      inline=True)
    e.add_field(name="Propriétaire", value=g.owner.mention,                   inline=True)
    e.add_field(name="Créé le",      value=g.created_at.strftime("%d/%m/%Y"), inline=True)
    e.add_field(name="Boosts",       value=g.premium_subscription_count,      inline=True)
    await ctx.send(embed=e)

# ═══════════════════════════════════════════════════════════════
#  COMMANDES — TEMPLATES / GENSETUP
# ═══════════════════════════════════════════════════════════════
@bot.command(name="templates", aliases=["tpl"])
@commands.has_permissions(administrator=True)
async def cmd_templates(ctx, template_id: str = ""):
    if template_id:
        tpl = get_template_by_id(template_id.lower())
        if not tpl:
            ids = ", ".join(f"`{t['id']}`" for t in SERVER_TEMPLATES)
            return await ctx.send(embed=embed_error(f"Template `{template_id}` introuvable.\nDisponibles : {ids}"))
        roles_count    = len([r for r in tpl["roles"] if r["name"] != "Muted"])
        channels_count = sum(len(c[2]) for c in tpl["structure"])
        roles_list     = "\n".join(f"`{r['name']}`" for r in tpl["roles"] if r["name"] != "Muted")
        cats_text      = "\n".join(f"{'🔒' if c[1] else '📂'} **{c[0]}** ({len(c[2])} salons)" for c in tpl["structure"])
        e = discord.Embed(title=f"{tpl['emoji']}  Template : {tpl['name_hint']}", description=tpl["description"], color=0x5865F2)
        e.add_field(name=f"🎭 Rôles ({roles_count})",           value=roles_list[:1024],  inline=False)
        e.add_field(name=f"📂 Structure ({channels_count} salons)", value=cats_text[:1024], inline=False)
        e.add_field(name="🚀 Appliquer", value=f"`.gensetup {tpl['id']}`", inline=False)
        return await ctx.send(embed=e)

    e = discord.Embed(
        title="📋  Templates disponibles",
        description="`.gensetup <description>` ou `.gensetup <id>` pour appliquer\n`.templates <id>` pour le détail",
        color=0x5865F2
    )
    for tpl in SERVER_TEMPLATES:
        n_roles = len([r for r in tpl["roles"] if r["name"] != "Muted"])
        n_ch    = sum(len(c[2]) for c in tpl["structure"])
        n_cats  = len(tpl["structure"])
        e.add_field(
            name=f"{tpl['emoji']}  {tpl['name_hint']}",
            value=f"{tpl['description']}\n🎭 {n_roles} rôles · 📂 {n_cats} cats · 💬 {n_ch} salons\nID : `{tpl['id']}`",
            inline=False
        )
    await ctx.send(embed=e)

async def apply_template(ctx, tpl: dict, detected_theme: str):
    g = ctx.guild
    created_roles = {}
    roles_created = roles_skipped = 0
    for rc in tpl["roles"]:
        existing = discord.utils.get(g.roles, name=rc["name"])
        if existing:
            created_roles[rc["name"]] = existing
            roles_skipped += 1
        else:
            r = await g.create_role(name=rc["name"], color=rc["color"], hoist=rc["hoist"],
                                    reason=f"gensetup par {ctx.author}")
            created_roles[rc["name"]] = r
            roles_created += 1

    everyone   = g.default_role
    muted_role = created_roles.get("Muted") or created_roles.get("🔇 Muted")
    admin_role = next((v for k, v in created_roles.items() if "admin" in k.lower() or "owner" in k.lower()), None)
    modo_role  = next((v for k, v in created_roles.items() if "modo" in k.lower() or "mod" in k.lower()), None)

    cats_created = channels_created = 0
    for cat_name, is_private, channels in tpl["structure"]:
        ow = {}
        if is_private:
            ow[everyone] = discord.PermissionOverwrite(read_messages=False)
            if admin_role: ow[admin_role] = discord.PermissionOverwrite(read_messages=True)
            if modo_role:  ow[modo_role]  = discord.PermissionOverwrite(read_messages=True)
        if muted_role:
            ow[muted_role] = discord.PermissionOverwrite(send_messages=False, speak=False)
        cat = discord.utils.get(g.categories, name=cat_name)
        if not cat:
            cat = await g.create_category(cat_name, overwrites=ow)
            cats_created += 1
        for ch_name, ch_type, ch_topic in channels:
            if discord.utils.get(g.channels, name=ch_name):
                continue
            if ch_type == "voice":
                await g.create_voice_channel(ch_name, category=cat)
            else:
                await g.create_text_channel(ch_name, category=cat, topic=ch_topic)
            channels_created += 1

    roles_list = " | ".join(r["name"] for r in tpl["roles"] if r["name"] not in ("Muted","🔇 Muted"))
    return discord.Embed(
        title=f"✅  Serveur généré — {tpl['name_hint']}",
        description=(
            f"**Thème :** {detected_theme}\n"
            f"**🎭 Rôles :** {roles_created} créé(s), {roles_skipped} existant(s)\n"
            f"{roles_list[:600]}\n\n"
            f"**📂 Catégories :** {cats_created} | **💬 Salons :** {channels_created}\n\n"
            "*Pense à faire `.ticket setup` pour activer les tickets !*"
        ),
        color=0x00FF88, timestamp=datetime.now(timezone.utc)
    ).set_footer(text=f"Généré par {ctx.author}")

@bot.command(name="gensetup")
@commands.has_permissions(administrator=True)
async def cmd_gensetup(ctx, *, prompt: str = ""):
    if not prompt:
        ids_list = "\n".join(f"• `.gensetup {t['id']}` — {t['emoji']} {t['name_hint']}" for t in SERVER_TEMPLATES)
        return await ctx.send(embed=discord.Embed(
            title="⚙️  Gensetup", color=0x5865F2,
            description=f"**Par description :** `.gensetup serveur gaming fps`\n**Par ID :**\n{ids_list}"
        ))
    msg = await ctx.send(embed=discord.Embed(description=f"🔍 Analyse : **{prompt}**\n⏳ Génération...", color=0x5865F2))
    tpl = get_template_by_id(prompt.strip().lower())
    if tpl:
        detected_theme = f"Template ID : `{tpl['id']}`"
    else:
        tpl, detected_theme = pick_template(prompt)
    result_embed = await apply_template(ctx, tpl, detected_theme)
    await msg.edit(content="", embed=result_embed)

@bot.command(name="setup")
@commands.has_permissions(administrator=True)
async def cmd_setup(ctx):
    msg = await ctx.send("⏳ Configuration du serveur SAB...")
    tpl = get_template_by_id("sab")
    result_embed = await apply_template(ctx, tpl, "Template SAB (fixe)")
    result_embed.description += "\n\n➡️ Copie l'ID de `🎮・updates-jeu` → `DISCORD_CHANNEL_ID` dans `.env`"
    await msg.edit(content="", embed=result_embed)

# ═══════════════════════════════════════════════════════════════
#  COMMANDES — GESTION AVANCÉE
# ═══════════════════════════════════════════════════════════════

# Stockage des avertissements : guild_id → {user_id → [liste warns]}
warn_data: dict[int, dict[int, list]] = {}


# ── Rôles Advertisement liés aux warns ──────────────────────
# Noms des rôles Advertisement (créés automatiquement si absents)
ADVERTISEMENT_ROLES = {
    1: "⚠️ Advertisement 1",
    2: "⚠️ Advertisement 2",
    3: "⚠️ Advertisement 3",
}

async def _get_or_create_advertisement_role(guild: discord.Guild, level: int) -> discord.Role | None:
    """Retourne (ou crée) le rôle Advertisement correspondant au niveau de warn."""
    role_name = ADVERTISEMENT_ROLES.get(level)
    if not role_name:
        return None
    role = discord.utils.get(guild.roles, name=role_name)
    if not role:
        colors = {1: discord.Color.yellow(), 2: discord.Color.orange(), 3: discord.Color.red()}
        try:
            role = await guild.create_role(
                name=role_name,
                color=colors.get(level, discord.Color.red()),
                hoist=False,
                reason=f"Rôle Advertisement {level} créé automatiquement par le système de warns"
            )
        except discord.Forbidden:
            return None
    return role

async def _apply_advertisement_role(member: discord.Member, warn_count: int):
    """
    Retire les anciens rôles Advertisement et attribue celui correspondant
    au nombre de warns (1, 2 ou 3). Au-delà de 3, garde Advertisement 3.
    """
    guild      = member.guild
    target_lvl = min(warn_count, 3)  # plafond à 3

    # Retirer tous les anciens rôles Advertisement
    for lvl, rname in ADVERTISEMENT_ROLES.items():
        old = discord.utils.get(guild.roles, name=rname)
        if old and old in member.roles:
            try:
                await member.remove_roles(old, reason="Mise à jour rôle Advertisement (warn)")
            except discord.Forbidden:
                pass

    # Attribuer le nouveau rôle
    new_role = await _get_or_create_advertisement_role(guild, target_lvl)
    if new_role:
        try:
            await member.add_roles(new_role, reason=f"Warn #{warn_count} → {ADVERTISEMENT_ROLES[target_lvl]}")
        except discord.Forbidden:
            pass
    return new_role

@bot.command(name="warn")
@commands.has_permissions(manage_messages=True)
# permission: manage_messages (owner bypass enabled)
async def cmd_warn(ctx, member: discord.Member, *, reason: str = "Aucune raison"):
    """Avertit un membre, log l'avertissement et attribue le rôle Advertisement correspondant."""
    if member.bot:
        return await ctx.send(embed=embed_error("Impossible d'avertir un bot."))
    guild_warns = warn_data.setdefault(ctx.guild.id, {})
    user_warns  = guild_warns.setdefault(member.id, [])
    entry = {
        "raison":    reason,
        "par":       str(ctx.author),
        "date":      datetime.now(timezone.utc).strftime("%d/%m/%Y %H:%M"),
        "numero":    len(user_warns) + 1,
    }
    user_warns.append(entry)
    total_warns = len(user_warns)

    # ── Attribution du rôle Advertisement ───────────────────
    adv_role = await _apply_advertisement_role(member, total_warns)
    adv_mention = adv_role.mention if adv_role else "❌ (permission manquante)"

    e = discord.Embed(
        title=f"⚠️  Avertissement #{entry['numero']}",
        color=0xFEE75C,
        timestamp=datetime.now(timezone.utc)
    )
    e.add_field(name="👤 Membre",        value=member.mention,    inline=True)
    e.add_field(name="🛡️ Staff",         value=format_staff(ctx.author), inline=True)
    e.add_field(name="📋 Raison",        value=reason,             inline=False)
    e.add_field(name="📊 Total warns",   value=str(total_warns),   inline=True)
    e.add_field(name="🏷️ Rôle attribué", value=adv_mention,        inline=True)
    e.set_thumbnail(url=member.display_avatar.url)
    e.set_footer(text=f"ID : {member.id}")
    await ctx.send(embed=e)

    try:
        dm = discord.Embed(
            title=f"⚠️  Tu as reçu un avertissement sur {ctx.guild.name}",
            description=(
                f"**Raison :** {reason}\n"
                f"**Par :** {ctx.author}\n"
                f"**Warn #{entry['numero']}**\n\n"
                f"🏷️ Rôle attribué : **{adv_role.name if adv_role else 'N/A'}**"
            ),
            color=0xFEE75C
        )
        await member.send(embed=dm)
    except discord.Forbidden:
        pass

    log_e = discord.Embed(title="⚠️ [BOT] Warn", color=0xFEE75C, timestamp=datetime.now(timezone.utc))
    log_e.add_field(name="👤 Membre",        value=f"{member.mention} (`{member.id}`)", inline=True)
    log_e.add_field(name="🛡️ Staff",         value=format_staff(ctx.author),            inline=True)
    log_e.add_field(name="📋 Raison",        value=reason,                               inline=False)
    log_e.add_field(name="📊 Total warns",   value=str(total_warns),                    inline=True)
    log_e.add_field(name="🏷️ Rôle attribué", value=adv_role.name if adv_role else "N/A", inline=True)
    log_e.set_footer(text=f"Salon : #{ctx.channel.name} • Par {ctx.author.display_name} ({ctx.author})")
    await send_log(ctx.guild, log_e)

@bot.command(name="warnings", aliases=["warns"])
async def cmd_warnings(ctx, member: discord.Member = None):
    """Affiche les avertissements d'un membre."""
    member = member or ctx.author
    guild_warns = warn_data.get(ctx.guild.id, {})
    user_warns  = guild_warns.get(member.id, [])
    if not user_warns:
        return await ctx.send(embed=embed_success(f"{member.mention} n'a aucun avertissement."))
    e = discord.Embed(
        title=f"⚠️  Avertissements de {member.display_name} ({len(user_warns)})",
        color=0xFEE75C,
        timestamp=datetime.now(timezone.utc)
    )
    for w in user_warns[-10:]:
        e.add_field(
            name=f"Warn #{w['numero']} — {w['date']}",
            value=f"**Raison :** {w['raison']}\n**Par :** {w['par']}",
            inline=False
        )
    e.set_thumbnail(url=member.display_avatar.url)
    await ctx.send(embed=e)

@bot.command(name="clearwarns", aliases=["delwarns"])
# permission: manage_messages (owner bypass enabled)
async def cmd_clearwarns(ctx, member: discord.Member):
    """Efface tous les avertissements d'un membre."""
    guild_warns = warn_data.get(ctx.guild.id, {})
    if member.id not in guild_warns or not guild_warns[member.id]:
        return await ctx.send(embed=embed_error(f"{member.mention} n'a aucun avertissement."))
    count = len(guild_warns[member.id])
    guild_warns[member.id] = []
    await ctx.send(embed=embed_success(f"**{count}** avertissement(s) supprimé(s) pour {member.mention}."))

@bot.command(name="delwarn")
@commands.has_permissions(manage_messages=True)
# permission: manage_messages (owner bypass enabled)
async def cmd_delwarn(ctx, member: discord.Member, numero: int):
    """Supprime un avertissement spécifique par numéro."""
    guild_warns = warn_data.get(ctx.guild.id, {})
    user_warns  = guild_warns.get(member.id, [])
    target = next((w for w in user_warns if w["numero"] == numero), None)
    if not target:
        return await ctx.send(embed=embed_error(f"Warn #{numero} introuvable pour {member.mention}."))
    user_warns.remove(target)
    await ctx.send(embed=embed_success(f"Warn #{numero} supprimé pour {member.mention}."))

@bot.command(name="lock")
@commands.has_permissions(manage_channels=True)
# permission: manage_channels (owner bypass enabled)
async def cmd_lock(ctx, channel: discord.TextChannel = None):
    """Verrouille un salon (personne ne peut plus écrire)."""
    channel = channel or ctx.channel
    await channel.set_permissions(ctx.guild.default_role, send_messages=False)
    e = discord.Embed(
        title="🔒  Salon verrouillé",
        description=f"{channel.mention} est maintenant verrouillé.\nSeul le staff peut écrire.",
        color=0xFF4500
    )
    e.set_footer(text=f"Verrouillé par {ctx.author}")
    await ctx.send(embed=e)
    log_e = discord.Embed(title="🔒 [BOT] Lock", color=0xFF4500, timestamp=datetime.now(timezone.utc))
    log_e.add_field(name="📍 Salon",  value=channel.mention,    inline=True)
    log_e.add_field(name="🛡️ Staff",  value=format_staff(ctx.author), inline=True)
    log_e.set_footer(text=f"Salon : #{ctx.channel.name} • Par {ctx.author.display_name} ({ctx.author})")
    await send_log(ctx.guild, log_e)

@bot.command(name="unlock")
@commands.has_permissions(manage_channels=True)
# permission: manage_channels (owner bypass enabled)
async def cmd_unlock(ctx, channel: discord.TextChannel = None):
    """Déverrouille un salon."""
    channel = channel or ctx.channel
    await channel.set_permissions(ctx.guild.default_role, send_messages=None)
    e = discord.Embed(
        title="🔓  Salon déverrouillé",
        description=f"{channel.mention} est maintenant accessible à tous.",
        color=0x00FF88
    )
    e.set_footer(text=f"Déverrouillé par {ctx.author}")
    await ctx.send(embed=e)
    log_e = discord.Embed(title="🔓 [BOT] Unlock", color=0x00FF88, timestamp=datetime.now(timezone.utc))
    log_e.add_field(name="📍 Salon",  value=channel.mention,    inline=True)
    log_e.add_field(name="🛡️ Staff",  value=format_staff(ctx.author), inline=True)
    log_e.set_footer(text=f"Salon : #{ctx.channel.name} • Par {ctx.author.display_name} ({ctx.author})")
    await send_log(ctx.guild, log_e)



@bot.command(name="lockall", aliases=["lk"])
@commands.has_permissions(manage_channels=True)
async def cmd_lockall(ctx, *, raison: str = "Serveur verrouillé par le staff."):
    """Verrouille TOUS les salons. Alias : +lk"""
    msg = await ctx.send(embed=discord.Embed(description="⏳ Verrouillage en cours...", color=0xFF4500))
    locked, failed = [], []
    for ch in ctx.guild.text_channels:
        try:
            await ch.set_permissions(ctx.guild.default_role, send_messages=False)
            locked.append(ch)
        except Exception:
            failed.append(ch)
    desc = (
        f"**{len(locked)}** salon(s) verrouillé(s) sur **{len(ctx.guild.text_channels)}**.\n\n"
        f"📋 **Raison :** {raison}\n\n"
        f"Déverrouiller un salon : `.unlock #salon`\n"
        f"Tout déverrouiller : `.unlockall`"
    )
    e = discord.Embed(title="🔒  Serveur verrouillé — Lock All", description=desc, color=0xFF4500, timestamp=datetime.now(timezone.utc))
    if failed:
        e.add_field(name="⚠️ Ignorés", value=", ".join(ch.mention for ch in failed[:10]), inline=False)
    e.set_footer(text=f"Par {ctx.author.display_name} ({ctx.author})")
    await msg.edit(embed=e)
    log_e = discord.Embed(title="🔒 [BOT] Lock All", color=0xFF4500, timestamp=datetime.now(timezone.utc))
    log_e.add_field(name="🛡️ Staff",        value=format_staff(ctx.author), inline=True)
    log_e.add_field(name="✅ Lockés",        value=str(len(locked)),         inline=True)
    log_e.add_field(name="❌ Ignorés",       value=str(len(failed)),         inline=True)
    log_e.add_field(name="📋 Raison",        value=raison,                   inline=False)
    log_e.set_footer(text=f"Salon : #{ctx.channel.name} • Par {ctx.author.display_name} ({ctx.author})")
    await send_log(ctx.guild, log_e)


@bot.command(name="unlockall", aliases=["ulk"])
@commands.has_permissions(manage_channels=True)
async def cmd_unlockall(ctx, *, raison: str = "Serveur déverrouillé par le staff."):
    """Déverrouille TOUS les salons. Alias : +ulk"""
    msg = await ctx.send(embed=discord.Embed(description="⏳ Déverrouillage en cours...", color=0x00FF88))
    unlocked, failed = [], []
    for ch in ctx.guild.text_channels:
        try:
            await ch.set_permissions(ctx.guild.default_role, send_messages=None)
            unlocked.append(ch)
        except Exception:
            failed.append(ch)
    desc = (
        f"**{len(unlocked)}** salon(s) déverrouillé(s) sur **{len(ctx.guild.text_channels)}**.\n\n"
        f"📋 **Raison :** {raison}"
    )
    e = discord.Embed(title="🔓  Serveur déverrouillé — Unlock All", description=desc, color=0x00FF88, timestamp=datetime.now(timezone.utc))
    if failed:
        e.add_field(name="⚠️ Ignorés", value=", ".join(ch.mention for ch in failed[:10]), inline=False)
    e.set_footer(text=f"Par {ctx.author.display_name} ({ctx.author})")
    await msg.edit(embed=e)
    log_e = discord.Embed(title="🔓 [BOT] Unlock All", color=0x00FF88, timestamp=datetime.now(timezone.utc))
    log_e.add_field(name="🛡️ Staff",          value=format_staff(ctx.author), inline=True)
    log_e.add_field(name="✅ Débloqués",       value=str(len(unlocked)),        inline=True)
    log_e.add_field(name="❌ Ignorés",         value=str(len(failed)),          inline=True)
    log_e.add_field(name="📋 Raison",          value=raison,                    inline=False)
    log_e.set_footer(text=f"Salon : #{ctx.channel.name} • Par {ctx.author.display_name} ({ctx.author})")
    await send_log(ctx.guild, log_e)

@bot.command(name="slowmode", aliases=["slow"])
# permission: manage_channels (owner bypass enabled)
async def cmd_slowmode(ctx, secondes: int = 0):
    """Active/désactive le mode lent (0 = désactiver, max 21600s)."""
    secondes = max(0, min(secondes, 21600))
    await ctx.channel.edit(slowmode_delay=secondes)
    if secondes == 0:
        await ctx.send(embed=embed_success("Mode lent désactivé."))
    else:
        await ctx.send(embed=embed_success(f"Mode lent activé : **{secondes}s** entre chaque message."))
    log_e = discord.Embed(title="🐢 [BOT] Slowmode", color=0xFFA500, timestamp=datetime.now(timezone.utc))
    log_e.add_field(name="📍 Salon",   value=ctx.channel.mention,                                    inline=True)
    log_e.add_field(name="⏱️ Délai",   value=f"{secondes}s" if secondes > 0 else "Désactivé",       inline=True)
    log_e.add_field(name="🛡️ Staff",   value=format_staff(ctx.author),                                     inline=True)
    log_e.set_footer(text=f"Salon : #{ctx.channel.name} • Par {ctx.author.display_name} ({ctx.author})")
    await send_log(ctx.guild, log_e)

@bot.command(name="nuke")
# permission: manage_channels (owner bypass enabled)
@commands.has_permissions(administrator=True)
async def cmd_nuke(ctx):
    """Recrée le salon à l'identique (supprime tous les messages)."""
    channel = ctx.channel
    confirm_view = TicketCloseConfirmView(ctx.author)
    await ctx.send(embed=discord.Embed(
        title="💥  Nuke — Confirmation",
        description=(
            f"**{channel.name}** va être entièrement recréé.\n"
            "⚠️ **Tous les messages seront perdus.**\n\n"
            "Confirme dans les 30 secondes."
        ),
        color=0xFF0000
    ), view=confirm_view)
    await confirm_view.wait()
    if not confirm_view.result:
        return
    pos      = channel.position
    new_ch   = await channel.clone(reason=f"Nuke par {ctx.author}")
    await new_ch.edit(position=pos)
    await channel.delete(reason=f"Nuke par {ctx.author}")
    await new_ch.send(embed=discord.Embed(
        description=f"💥 Salon nuke par {ctx.author.mention}.",
        color=0xFF4500
    ))

@bot.command(name="announce", aliases=["ann"])
# permission: manage_messages (owner bypass enabled)
async def cmd_announce(ctx, channel: discord.TextChannel = None, *, message: str):
    """Envoie une annonce dans un salon."""
    target = channel or ctx.channel
    e = discord.Embed(
        description=message,
        color=0x5865F2,
        timestamp=datetime.now(timezone.utc)
    )
    e.set_author(name=ctx.guild.name, icon_url=ctx.guild.icon.url if ctx.guild.icon else None)
    e.set_footer(text=f"Annonce par {ctx.author.display_name}")
    await target.send(embed=e)
    if target != ctx.channel:
        await ctx.message.delete()
        await ctx.send(embed=embed_success(f"Annonce envoyée dans {target.mention}."), delete_after=5)

@bot.command(name="regle", aliases=["reglement", "règles", "règlement"])
@commands.has_permissions(manage_messages=True)
async def cmd_regle(ctx, channel: discord.TextChannel = None):
    """
    Poste le règlement RP complet dans le salon cible (ou salon actuel).
    Usage : +regle   |   +regle #règles
    """
    target = channel or ctx.channel

    # ── Embed 1 : Header ────────────────────────────────────────
    e0 = discord.Embed(
        title="📜  Règlement — Roleplay",
        description=(
            "Bienvenue sur le serveur. Avant de commencer à jouer, lis attentivement "
            "ce règlement. En restant sur le serveur, tu acceptes toutes les règles ci-dessous.\n\n"
            "*Le non-respect des règles entraîne un warn, un mute, un kick ou un ban selon la gravité.*"
        ),
        color=0x2B2D31
    )
    e0.set_image(url="https://i.imgur.com/HX9Ht9W.png")  # bannière optionnelle
    await target.send(embed=e0)

    # ── Embed 2 : Règles générales ───────────────────────────────
    e1 = discord.Embed(
        title="⚖️  Règles Générales",
        color=0x5865F2
    )
    e1.add_field(inline=False, name="〔 1 〕Respect & Bienveillance",
        value=(
            "Le respect est obligatoire envers tous les membres, qu'ils soient joueurs ou staff. "
            "Les insultes, harcèlements, discriminations (racisme, homophobie, etc.) sont **strictement interdits** "
            "et entraînent un ban immédiat."
        ))
    e1.add_field(inline=False, name="〔 2 〕Pas de NSFW",
        value=(
            "Tout contenu à caractère sexuel explicite est interdit, que ce soit en RP ou hors RP. "
            "Les scènes intimes doivent rester **implicites et hors-salon**."
        ))
    e1.add_field(inline=False, name="〔 3 〕Pas de spam / pub",
        value=(
            "Le spam de messages, mentions, ou la publicité pour d'autres serveurs Discord sans accord du staff est interdit."
        ))
    e1.add_field(inline=False, name="〔 4 〕Une seule identité",
        value=(
            "Un compte Discord = un personnage principal. Les multi-comptes sont interdits. "
            "Si tu veux jouer un deuxième personnage, demande l'accord du staff."
        ))
    await target.send(embed=e1)

    # ── Embed 3 : Règles RP ──────────────────────────────────────
    e2 = discord.Embed(
        title="🎭  Règles du Roleplay",
        color=0x9B59B6
    )
    e2.add_field(inline=False, name="〔 5 〕Séparation IC / OOC",
        value=(
            "**IC (In Character)** = ce que ton personnage dit/fait.\n"
            "**OOC (Out Of Character)** = toi en dehors du RP.\n"
            "Ne jamais mélanger les deux. Ce qui se passe IC ne te concerne pas personnellement. "
            "Utilise `(( ... ))` pour parler OOC dans un salon RP si nécessaire."
        ))
    e2.add_field(inline=False, name="〔 6 〕Pas de God-modding",
        value=(
            "Interdit d'écrire les actions ou réactions d'un autre personnage sans son accord. "
            "Exemple interdit : *« Il frappe Marc et le tue. »* — tu ne décides pas pour Marc."
        ))
    e2.add_field(inline=False, name="〔 7 〕Pas de Meta-gaming",
        value=(
            "Utiliser des infos que **ton personnage ne peut pas connaître IC** est interdit. "
            "Ce que tu lis en OOC ne peut pas être utilisé en RP sans justification logique."
        ))
    e2.add_field(inline=False, name="〔 8 〕Pas de Power-play",
        value=(
            "Ton personnage n'est pas invincible. Il peut être blessé, arrêté, ou avoir tort. "
            "Les persos omnipotents, toujours vainqueurs, sont refusés."
        ))
    e2.add_field(inline=False, name="〔 9 〕Réalisme & Cohérence",
        value=(
            "Joue ton personnage de façon réaliste et cohérente avec l'univers du serveur. "
            "Lis bien le lore avant de commencer. Les actions doivent avoir du sens."
        ))
    await target.send(embed=e2)

    # ── Embed 4 : Règles de combat & mort ────────────────────────
    e3 = discord.Embed(
        title="⚔️  Combat & Mort",
        color=0xE74C3C
    )
    e3.add_field(inline=False, name="〔 10 〕Consentement avant le PvP",
        value=(
            "Avant tout conflit RP impliquant une blessure grave ou la mort d'un personnage, "
            "les deux joueurs doivent être **d'accord OOC**. Un combat surprise léger est accepté, "
            "mais jamais une mort sans accord préalable."
        ))
    e3.add_field(inline=False, name="〔 11 〕Mort définitive (PKill)",
        value=(
            "La mort définitive d'un personnage (**PKill**) doit être validée par le **Maître du Jeu**. "
            "Sans validation MJ, ton personnage est simplement blessé/KO, pas mort."
        ))
    e3.add_field(inline=False, name="〔 12 〕Règle d'amnésie post-mort",
        value=(
            "Si ton personnage est KO ou gravement blessé lors d'une scène, il ne se souvient pas "
            "des événements qui ont précédé sa perte de conscience."
        ))
    await target.send(embed=e3)

    # ── Embed 5 : Fiche & Staff ──────────────────────────────────
    e4 = discord.Embed(
        title="📋  Fiche Personnage & Staff",
        color=0x2ECC71
    )
    e4.add_field(inline=False, name="〔 13 〕Fiche obligatoire",
        value=(
            "Tu dois soumettre ta **fiche personnage** dans le salon dédié et attendre sa validation "
            "avant de commencer à RP. Jouer sans fiche validée entraîne un kick immédiat des salons RP."
        ))
    e4.add_field(inline=False, name="〔 14 〕Décisions du Staff",
        value=(
            "Les décisions du staff et des Maîtres du Jeu sont finales. "
            "Si tu contestes une décision, fais-le calmement en ticket, jamais en public."
        ))
    e4.add_field(inline=False, name="〔 15 〕Signalement",
        value=(
            "Pour signaler un problème (comportement toxique, triche, bug RP), "
            "ouvre un ticket dans le salon prévu. Ne règle jamais un conflit en public."
        ))
    await target.send(embed=e4)

    # ── Embed 6 : Footer / Validation ───────────────────────────
    e5 = discord.Embed(
        description=(
            "✅  En lisant ce règlement, tu t'engages à le respecter.\n"
            "🎫  Pour toute question, ouvre un ticket.\n"
            "🎭  Bon roleplay à tous !"
        ),
        color=0x2B2D31,
        timestamp=datetime.now(timezone.utc)
    )
    e5.set_footer(text=f"Règlement posté par {ctx.author.display_name} • {ctx.guild.name}")
    await target.send(embed=e5)

    # Confirmation discrète à l'auteur
    if target != ctx.channel:
        await ctx.send(embed=embed_success(f"Règlement posté dans {target.mention} ✅"), delete_after=5)
        try:
            await ctx.message.delete()
        except discord.Forbidden:
            pass

@bot.command(name="poll")
# permission: manage_messages (owner bypass enabled)
async def cmd_poll(ctx, *, question: str):
    """Crée un sondage 👍/👎 avec la question donnée."""
    e = discord.Embed(
        title="📊  Sondage",
        description=question,
        color=0x5865F2,
        timestamp=datetime.now(timezone.utc)
    )
    e.set_footer(text=f"Sondage par {ctx.author.display_name}")
    msg = await ctx.send(embed=e)
    await msg.add_reaction("👍")
    await msg.add_reaction("👎")
    try:
        await ctx.message.delete()
    except discord.Forbidden:
        pass

@bot.command(name="setnick", aliases=["nick"])
# permission: manage_nicknames (owner bypass enabled)
async def cmd_setnick(ctx, member: discord.Member, *, surnom: str = ""):
    """Change le surnom d'un membre (vide = reset)."""
    ancien = member.nick or member.name
    try:
        await member.edit(nick=surnom or None, reason=f"Nick modifié par {ctx.author}")
    except discord.Forbidden:
        return await ctx.send(embed=embed_error("Je ne peux pas modifier le surnom de ce membre."))
    nouveau = surnom or member.name
    await ctx.send(embed=embed_success(f"Surnom de {member.mention} : `{ancien}` → `{nouveau}`"))

@bot.command(name="topic")
@commands.has_permissions(manage_channels=True)
# permission: manage_channels (owner bypass enabled)
async def cmd_topic(ctx, *, sujet: str = ""):
    """Change le sujet/description du salon actuel."""
    await ctx.channel.edit(topic=sujet or None, reason=f"Sujet modifié par {ctx.author}")
    if sujet:
        await ctx.send(embed=embed_success(f"Sujet mis à jour : *{sujet}*"))
    else:
        await ctx.send(embed=embed_success("Sujet du salon supprimé."))

@bot.command(name="pin")
@commands.has_permissions(manage_messages=True)
# permission: manage_messages (owner bypass enabled)
async def cmd_pin(ctx):
    """Épingle le message auquel tu réponds."""
    if not ctx.message.reference:
        return await ctx.send(embed=embed_error("Réponds à un message pour l'épingler."))
    try:
        ref_msg = await ctx.channel.fetch_message(ctx.message.reference.message_id)
        await ref_msg.pin(reason=f"Épinglé par {ctx.author}")
        await ctx.send(embed=embed_success("Message épinglé."), delete_after=5)
    except discord.Forbidden:
        await ctx.send(embed=embed_error("Permission insuffisante pour épingler."))

@bot.command(name="unpin")
@commands.has_permissions(manage_messages=True)
# permission: manage_messages (owner bypass enabled)
async def cmd_unpin(ctx):
    """Désépingle le message auquel tu réponds."""
    if not ctx.message.reference:
        return await ctx.send(embed=embed_error("Réponds à un message pour le désépingler."))
    try:
        ref_msg = await ctx.channel.fetch_message(ctx.message.reference.message_id)
        await ref_msg.unpin(reason=f"Désépinglé par {ctx.author}")
        await ctx.send(embed=embed_success("Message désépinglé."), delete_after=5)
    except discord.Forbidden:
        await ctx.send(embed=embed_error("Permission insuffisante."))

@bot.command(name="listpins", aliases=["pins"])
async def cmd_listpins(ctx):
    """Liste les messages épinglés du salon."""
    pins = await ctx.channel.pins()
    if not pins:
        return await ctx.send(embed=embed_error("Aucun message épinglé dans ce salon."))
    lines = []
    for p in pins[:10]:
        content = (p.content[:60] + "...") if len(p.content) > 60 else p.content or "[Embed]"
        lines.append(f"• **{p.author.display_name}** — [{content}]({p.jump_url})")
    e = discord.Embed(
        title=f"📌  Messages épinglés ({len(pins)})",
        description="\n".join(lines),
        color=0x5865F2
    )
    await ctx.send(embed=e)

@bot.command(name="purge")
@commands.has_permissions(manage_messages=True)
# permission: manage_messages (owner bypass enabled)
async def cmd_purge(ctx, member: discord.Member, amount: int = 20):
    """Supprime les N derniers messages d'un membre spécifique."""
    amount = min(amount, 200)
    deleted = await ctx.channel.purge(
        limit=200,
        check=lambda m: m.author == member,
        bulk=True
    )
    deleted = deleted[:amount]
    m = await ctx.send(embed=embed_success(
        f"{len(deleted)} message(s) de {member.mention} supprimé(s)."
    ))
    await m.delete(delay=5)

@bot.command(name="banlist", aliases=["bans"])
# permission: ban_members (owner bypass enabled)
async def cmd_banlist(ctx):
    """Affiche la liste des membres bannis."""
    bans = [entry async for entry in ctx.guild.bans(limit=50)]
    if not bans:
        return await ctx.send(embed=embed_success("Aucun membre banni sur ce serveur."))
    lines = [f"• **{entry.user}** (`{entry.user.id}`) — {entry.reason or 'Aucune raison'}"
             for entry in bans[:20]]
    e = discord.Embed(
        title=f"🔨  Membres bannis ({len(bans)})",
        description="\n".join(lines),
        color=0xFF0000
    )
    if len(bans) > 20:
        e.set_footer(text=f"Affichage limité à 20 sur {len(bans)}")
    await ctx.send(embed=e)

@bot.command(name="hackban", aliases=["forceban"])
# permission: ban_members (owner bypass enabled)
async def cmd_hackban(ctx, user_id: int, *, reason: str = "Aucune raison"):
    """Bannit un utilisateur par son ID même s'il n'est pas sur le serveur."""
    try:
        user = await bot.fetch_user(user_id)
        await ctx.guild.ban(user, reason=reason, delete_message_days=0)
        await ctx.send(embed=discord.Embed(
            title="🔨  Hackban appliqué",
            description=f"**{user}** (`{user_id}`) banni.\nRaison : {reason}",
            color=0xFF0000
        ))
    except discord.NotFound:
        await ctx.send(embed=embed_error(f"Aucun utilisateur trouvé avec l'ID `{user_id}`."))
    except discord.Forbidden:
        await ctx.send(embed=embed_error("Permission insuffisante."))

@bot.command(name="softban")
@commands.has_permissions(ban_members=True)
# permission: ban_members (owner bypass enabled)
async def cmd_softban(ctx, member: discord.Member, *, reason: str = "Aucune raison"):
    """Banit puis débanit immédiatement pour supprimer les messages récents."""
    await member.ban(reason=f"Softban: {reason}", delete_message_days=7)
    await ctx.guild.unban(member, reason="Softban — déban automatique")
    e = discord.Embed(
        title="🧹  Softban effectué",
        description=f"**{member}** softbanni par {ctx.author.mention}\nRaison : {reason}\n*Messages récents supprimés, membre non banni définitivement.*",
        color=0xFF6B35
    )
    await ctx.send(embed=e)

@bot.command(name="tempban")
@commands.has_permissions(ban_members=True)
# permission: ban_members (owner bypass enabled)
async def cmd_tempban(ctx, member: discord.Member, jours: int = 1, *, reason: str = "Aucune raison"):
    """Bannit un membre pour X jours (supprime les messages de ces jours-là)."""
    jours = max(1, min(jours, 7))
    await member.ban(reason=f"Tempban {jours}j: {reason}", delete_message_days=jours)
    e = discord.Embed(
        title="⏱️  Tempban effectué",
        description=f"**{member}** banni **{jours} jour(s)** par {ctx.author.mention}\nRaison : {reason}",
        color=0xFF4500
    )
    await ctx.send(embed=e)

@bot.command(name="channelinfo", aliases=["chinfo"])
async def cmd_channelinfo(ctx, channel: discord.TextChannel = None):
    """Affiche les infos d'un salon."""
    channel = channel or ctx.channel
    e = discord.Embed(title=f"💬  {channel.name}", color=0x5865F2)
    e.add_field(name="ID",          value=str(channel.id),                              inline=True)
    e.add_field(name="Type",        value=str(channel.type).split(".")[-1],             inline=True)
    e.add_field(name="Position",    value=str(channel.position),                        inline=True)
    e.add_field(name="Catégorie",   value=channel.category.name if channel.category else "Aucune", inline=True)
    e.add_field(name="NSFW",        value="Oui" if channel.is_nsfw() else "Non",        inline=True)
    e.add_field(name="Slowmode",    value=f"{channel.slowmode_delay}s",                 inline=True)
    e.add_field(name="Créé le",     value=channel.created_at.strftime("%d/%m/%Y"),      inline=True)
    if channel.topic:
        e.add_field(name="Sujet",   value=channel.topic[:200],                          inline=False)
    pins = await channel.pins()
    e.add_field(name="📌 Épinglés", value=str(len(pins)),                               inline=True)
    await ctx.send(embed=e)

@bot.command(name="membercount", aliases=["mc"])
async def cmd_membercount(ctx):
    """Affiche le comptage détaillé des membres."""
    g = ctx.guild
    total   = g.member_count
    humans  = sum(1 for m in g.members if not m.bot)
    bots    = sum(1 for m in g.members if m.bot)
    online  = sum(1 for m in g.members if m.status != discord.Status.offline)
    e = discord.Embed(title=f"👥  Membres — {g.name}", color=0x5865F2)
    e.add_field(name="📊 Total",    value=str(total),  inline=True)
    e.add_field(name="👤 Humains",  value=str(humans), inline=True)
    e.add_field(name="🤖 Bots",     value=str(bots),   inline=True)
    e.add_field(name="🟢 En ligne", value=str(online), inline=True)
    e.add_field(name="⚫ Hors ligne",value=str(total - online), inline=True)
    await ctx.send(embed=e)

@bot.command(name="avatar", aliases=["av", "pfp"])
async def cmd_avatar(ctx, member: discord.Member = None):
    """Affiche l'avatar d'un membre en grand."""
    member = member or ctx.author
    e = discord.Embed(title=f"🖼️  Avatar de {member.display_name}", color=member.color)
    e.set_image(url=member.display_avatar.url)
    e.set_footer(text=f"ID : {member.id}")
    await ctx.send(embed=e)

@bot.command(name="embed")
@commands.has_permissions(manage_messages=True)
# permission: manage_messages (owner bypass enabled)
async def cmd_embed(ctx, couleur: str = "5865F2", *, texte: str):
    """Envoie un embed personnalisé. Usage : +embed [couleur_hex] <texte>"""
    try:
        color = int(couleur.lstrip("#"), 16)
    except ValueError:
        color = 0x5865F2
        texte = couleur + " " + texte
    e = discord.Embed(description=texte, color=color, timestamp=datetime.now(timezone.utc))
    e.set_footer(text=ctx.guild.name)
    try:
        await ctx.message.delete()
    except discord.Forbidden:
        pass
    await ctx.send(embed=e)

# ═══════════════════════════════════════════════════════════════
#  COMMANDE — AIDE (multi-embeds)
# ═══════════════════════════════════════════════════════════════
@bot.command(name="help")
async def cmd_help(ctx):
    footer = f"Préfixe : {PREFIX}  •  Sélectionne une catégorie ci-dessous"

    # ── Embed d'accueil ──────────────────────────────────────────
    home = discord.Embed(
        title="📖  Aide — Space Bot",
        description=(
            "Bienvenue dans le menu d'aide interactif !\n\n"
            "Utilise le **menu déroulant** ci-dessous pour naviguer entre les catégories.\n\n"
            "**Catégories disponibles :**\n"
            "🎮 `Jeu & Trade` — Steal a Brainrot, valeurs, updates\n"
            "🎫 `Tickets` — Système de tickets complet\n"
            "🛡️ `Modération` — Sanctions, salons, messages\n"
            "🎭 `Rôles & Membres` — Gestion des rôles et membres\n"
            "📨 `Invitations & Logs` — Suivi invitations et logs\n"
            "🎉 `Événements` — Gestion des événements\n"
            "⚙️ `Administration` — Templates, setup, FiveM RP\n"
            "🔧 `Dev Tools` — Outils réservés à l'owner"
        ),
        color=0x5865F2,
        timestamp=datetime.now(timezone.utc)
    )
    home.set_footer(text=footer)

    # ── Embeds par catégorie ─────────────────────────────────────
    CATEGORIES = {
        "jeu": discord.Embed(title="🎮  Jeu & Trade — Steal a Brainrot", color=0x5865F2, timestamp=datetime.now(timezone.utc)),
        "tickets": discord.Embed(title="🎫  Tickets", color=0xF1C40F, timestamp=datetime.now(timezone.utc)),
        "moderation": discord.Embed(title="🛡️  Modération", color=0xFF6B35, timestamp=datetime.now(timezone.utc)),
        "roles": discord.Embed(title="🎭  Rôles & Membres", color=0x9B59B6, timestamp=datetime.now(timezone.utc)),
        "invitations": discord.Embed(title="📨  Invitations & Logs", color=0x1ABC9C, timestamp=datetime.now(timezone.utc)),
        "evenements": discord.Embed(title="🎉  Événements", color=0xE91E63, timestamp=datetime.now(timezone.utc)),
        "administration": discord.Embed(title="⚙️  Administration & Serveur", color=0x00FF88, timestamp=datetime.now(timezone.utc)),
        "dev": discord.Embed(title="🔧  Dev Tools", color=0xFF4500, timestamp=datetime.now(timezone.utc)),
    }

    CATEGORIES["jeu"].add_field(name="📊 Valeurs & Updates", inline=False, value=(
        "`.trade` — Tier list des valeurs (MoonValues)\n"
        "`.update` — Dernière mise à jour du jeu (API Roblox)"
    ))
    CATEGORIES["jeu"].set_footer(text=footer)

    CATEGORIES["tickets"].add_field(name="⚙️ Configuration", inline=False, value=(
        "`.ticket` — Voir la config actuelle du système\n"
        "`.ticket setup` — Assistant de configuration (3 étapes)\n"
        "`.ticket panel [titre]` — Envoyer le panneau d'ouverture"
    ))
    CATEGORIES["tickets"].add_field(name="🎫 Gestion des tickets", inline=False, value=(
        "`.ticket list` — Lister les tickets ouverts\n"
        "`.ticket close` — Fermer le ticket + transcript\n"
        "`.ticket add @user` — Ajouter un membre au ticket\n"
        "`.ticket remove @user` — Retirer un membre du ticket\n"
        "`.ticket claim` / `.ticket unclaim` — Prendre/libérer en charge\n"
        "`.ticket priority low/medium/high` — Changer la priorité\n"
        "`.ticket rename <nom>` — Renommer le ticket\n"
        "`.ticket transcript` — Exporter l'historique en fichier"
    ))
    CATEGORIES["tickets"].set_footer(text=footer)

    CATEGORIES["moderation"].add_field(name="⚠️ Avertissements", inline=False, value=(
        "`.warn @user [raison]` — Avertir un membre\n"
        "`.warnings [@user]` — Voir les warns d'un membre\n"
        "`.delwarn @user <n°>` — Supprimer un warn précis\n"
        "`.clearwarns @user` — Effacer tous les warns"
    ))
    CATEGORIES["moderation"].add_field(name="🚫 Sanctions", inline=False, value=(
        "`.kick @user [raison]` — Expulser un membre\n"
        "`.ban @user [raison]` — Bannir un membre\n"
        "`.unban <id>` — Débannir par ID\n"
        "`.softban @user [raison]` — Ban + déban immédiat (purge messages)\n"
        "`.tempban @user <jours> [raison]` — Ban temporaire\n"
        "`.hackban <id> [raison]` — Bannir quelqu'un hors du serveur par ID\n"
        "`.banlist` — Voir la liste des membres bannis\n"
        "`.mute @user [raison]` — Mettre en sourdine\n"
        "`.unmute @user` — Retirer le mute"
    ))
    CATEGORIES["moderation"].add_field(name="🗑️ Nettoyage & Salons", inline=False, value=(
        "`.clear [n]` — Supprimer N messages (défaut : 10)\n"
        "`.purge @user [n]` — Purger les messages d'un membre\n"
        "`.nuke` — Recréer le salon (purge totale)\n"
        "`.lock [#salon]` — Verrouiller un salon\n"
        "`.unlock [#salon]` — Déverrouiller un salon\n"
        "`.lockall` — Verrouiller tous les salons\n"
        "`.unlockall` — Déverrouiller tous les salons\n"
        "`.slowmode [secondes]` — Mode lent (0 = désactiver)\n"
        "`.topic <texte>` — Changer le sujet du salon\n"
        "`.channelinfo [#salon]` — Infos détaillées sur un salon"
    ))
    CATEGORIES["moderation"].add_field(name="📌 Épingles & Communications", inline=False, value=(
        "`.pin` — Épingler un message (réponds à un message)\n"
        "`.unpin` — Désépingler un message\n"
        "`.listpins` — Voir les messages épinglés\n"
        "`.announce [#salon] <message>` — Envoyer une annonce\n"
        "`.regle [#salon]` — Poster le règlement RP complet\n"
        "`.poll <question>` — Créer un sondage 👍👎\n"
        "`.embed [couleur_hex] <texte>` — Envoyer un message embed\n"
        "`.setnick @user [surnom]` — Changer le surnom d'un membre"
    ))
    CATEGORIES["moderation"].set_footer(text=footer)

    CATEGORIES["roles"].add_field(name="🏷️ Gestion des rôles", inline=False, value=(
        "`.addrole @user <rôle>` — Donner un rôle à un membre\n"
        "`.delrole @user <rôle>` — Retirer un rôle à un membre\n"
        "`.createrole <nom>` — Créer un nouveau rôle\n"
        "`.deleterole <nom>` — Supprimer un rôle existant\n"
        "`.listroles` — Lister tous les rôles du serveur\n"
        "`.roleinfo <nom>` — Infos détaillées sur un rôle\n"
        "`.setup_roles` — Créer tous les rôles FiveM RP\n"
        "`.conf [#salon]` — Appliquer les permissions aux rôles"
    ))
    CATEGORIES["roles"].add_field(name="🔄 Autorole", inline=False, value=(
        "`.autorole set <rôle>` — Attribuer automatiquement un rôle aux nouveaux membres\n"
        "`.autorole remove` — Désactiver l'autorole\n"
        "`.autorole status` — Voir la configuration actuelle"
    ))
    CATEGORIES["roles"].add_field(name="👤 Informations membres", inline=False, value=(
        "`.userinfo [@user]` — Infos détaillées sur un membre\n"
        "`.avatar [@user]` — Voir l'avatar en grand\n"
        "`.membercount` — Comptage détaillé des membres\n"
        "`.serverinfo` — Infos générales sur le serveur\n"
        "`.hierarchie` — Voir la hiérarchie staff du serveur\n"
        "`.servers` — Voir les serveurs où est le bot (owner)"
    ))
    CATEGORIES["roles"].set_footer(text=footer)

    CATEGORIES["invitations"].add_field(name="📨 Suivi des invitations", inline=False, value=(
        "`.invite [@user]` — Voir ses stats d'invitation (ou celles d'un membre)\n"
        "`.invitetop` — Classement des meilleurs inviters du serveur"
    ))
    CATEGORIES["invitations"].add_field(name="📋 Configuration des logs", inline=False, value=(
        "`.setlogs [#salon]` — Définir le salon de logs général\n"
        "`.setinvitelogs [#salon]` — Définir le salon de logs des invitations"
    ))
    CATEGORIES["invitations"].add_field(name="🤖 Logs automatiques", inline=False, value=(
        "Le bot log automatiquement dans le salon configuré :\n"
        "• Arrivées et départs de membres (avec l'inviteur)\n"
        "• Attributions/retraits de rôles (`.addrole`, `.delrole`)\n"
        "• Sanctions (warn, kick, ban, mute...)\n"
        "• Fermetures de tickets\n"
        "• Configuration serveur (`.conf`, `.setup_roles`)"
    ))
    CATEGORIES["invitations"].set_footer(text=footer)

    CATEGORIES["evenements"].add_field(name="🎉 Gestion des événements", inline=False, value=(
        "`.evenement <titre> | <desc> | <date> | [#salon]` — Créer un événement\n"
        "`.events` — Lister tous les événements à venir\n"
        "`.eventinfo <id>` — Voir les détails d'un événement\n"
        "`.delevent <id>` — Supprimer un événement\n"
        "`.seteventchannel [#salon]` — Définir le salon des annonces d'événements"
    ))
    CATEGORIES["evenements"].set_footer(text=footer)

    CATEGORIES["administration"].add_field(name="🏗️ Templates & Setup", inline=False, value=(
        "`.setup` — Applique le template SAB complet (salons + rôles)\n"
        "`.gensetup <description>` — Génère un setup par description IA\n"
        "`.gensetup <id>` — Applique un template précis\n"
        "`.applyroles <id>` — Applique uniquement les rôles d'un template\n"
        "`.templates` — Voir tous les templates disponibles\n"
        "`.templates <id>` — Voir le détail d'un template\n"
        "**IDs :** `sab` `fps` `minecraft` `anime` `musique` `dev` `ecole` `generic`"
    ))
    CATEGORIES["administration"].add_field(name="🎮 FiveM RP", inline=False, value=(
        "`.cx` — Crée toute la structure de salons & catégories FiveM RP\n"
        "`.setup_roles` — Crée tous les rôles FiveM RP (Staff + Membres + Perms IG)\n"
        "`.conf [#salon]` — Configure les permissions des rôles existants\n"
        "`.hierarchie` — Affiche la hiérarchie staff du serveur\n"
        "`.regle [#salon]` — Poste le règlement RP complet"
    ))
    CATEGORIES["administration"].set_footer(text=footer)

    CATEGORIES["dev"].add_field(name="🔧 Outils Owner uniquement", inline=False, value=(
        "`.dev` — Voir les outils développeur\n"
        "`.dev all` — Supprimer tous les salons et rôles ⚠️\n"
        "`.dev role` — Supprimer uniquement les rôles\n"
        "`.hg` — Se donner le rôle Haut Gradé\n"
        "`.dmall` — Envoyer un DM à tous les membres de tous les serveurs"
    ))
    CATEGORIES["dev"].set_footer(text=footer)

    # ── Select Menu ──────────────────────────────────────────────
    class HelpSelect(discord.ui.Select):
        def __init__(self):
            options = [
                discord.SelectOption(label="🏠 Accueil",           value="home",          description="Retourner au menu principal"),
                discord.SelectOption(label="🎮 Jeu & Trade",        value="jeu",           description="Steal a Brainrot, valeurs, updates"),
                discord.SelectOption(label="🎫 Tickets",            value="tickets",       description="Système de tickets complet"),
                discord.SelectOption(label="🛡️ Modération",         value="moderation",    description="Sanctions, salons, messages"),
                discord.SelectOption(label="🎭 Rôles & Membres",    value="roles",         description="Gestion des rôles et membres"),
                discord.SelectOption(label="📨 Invitations & Logs", value="invitations",   description="Suivi invitations et logs"),
                discord.SelectOption(label="🎉 Événements",         value="evenements",    description="Création et gestion d'événements"),
                discord.SelectOption(label="⚙️ Administration",     value="administration",description="Templates, setup, FiveM RP"),
                discord.SelectOption(label="🔧 Dev Tools",          value="dev",           description="Outils réservés à l'owner"),
            ]
            super().__init__(placeholder="📂  Choisir une catégorie…", min_values=1, max_values=1, options=options)

        async def callback(self, interaction: discord.Interaction):
            if interaction.user.id != ctx.author.id:
                return await interaction.response.send_message(
                    "❌ Seule la personne qui a utilisé `.help` peut naviguer dans ce menu.", ephemeral=True
                )
            if self.values[0] == "home":
                await interaction.response.edit_message(embed=home)
            else:
                await interaction.response.edit_message(embed=CATEGORIES[self.values[0]])

    class HelpView(discord.ui.View):
        def __init__(self):
            super().__init__(timeout=120)
            self.add_item(HelpSelect())

        async def on_timeout(self):
            try:
                for item in self.children:
                    item.disabled = True
                await self.message.edit(view=self)
            except Exception:
                pass

    view = HelpView()
    msg = await ctx.send(embed=home, view=view)
    view.message = msg



# ═══════════════════════════════════════════════════════════════
#  DEV TOOLS (Owner uniquement)
# ═══════════════════════════════════════════════════════════════
@bot.group(name="dev", invoke_without_command=True)
@commands.is_owner()
async def cmd_dev(ctx):
    e = discord.Embed(title="🔧  Dev Tools", color=0xFF4500)
    e.add_field(name="Commandes", value=(
        "`.dev all` — Supprime tout (salons + rôles)\n"
        "`.dev role` — Supprime uniquement les rôles\n"
        "`.role <id>` — Applique les rôles d'un template"
    ), inline=False)
    await ctx.send(embed=e)

@cmd_dev.command(name="role")
@commands.is_owner()
async def cmd_dev_role(ctx):
    """Supprime tous les rôles du serveur (sauf ceux du proprio et du bot)."""
    g = ctx.guild
    confirm_embed = discord.Embed(
        title="⚠️  Supprimer tous les rôles ?",
        description="Réagis ✅ pour confirmer ou ❌ pour annuler. *15s.*",
        color=0xFF0000
    )
    confirm_msg = await ctx.send(embed=confirm_embed)
    await confirm_msg.add_reaction("✅")
    await confirm_msg.add_reaction("❌")

    def check(reaction, user):
        return user == ctx.author and str(reaction.emoji) in ["✅","❌"] and reaction.message.id == confirm_msg.id

    try:
        reaction, _ = await bot.wait_for("reaction_add", timeout=15.0, check=check)
    except Exception:
        return await confirm_msg.edit(embed=discord.Embed(description="⏰ Temps écoulé.", color=0xFFA500))

    if str(reaction.emoji) == "❌":
        return await confirm_msg.edit(embed=discord.Embed(description="❌ Annulé.", color=0xFFA500))

    await confirm_msg.edit(embed=discord.Embed(description="🗑️ Suppression des rôles...", color=0xFF4500))
    bot_top_role = g.me.top_role
    owner        = g.owner
    dr = sk = 0
    for role in list(g.roles):
        if role.is_default() or role >= bot_top_role or role.managed:
            sk += 1; continue
        if owner and role in owner.roles:
            sk += 1; continue
        try:
            await role.delete(reason=f".dev role par {ctx.author}")
            dr += 1
        except Exception:
            sk += 1
    await ctx.send(embed=discord.Embed(
        description=f"✅ **{dr}** rôles supprimés · **{sk}** ignorés (proprio / bot)\n`.role <id>` pour remettre les rôles d'un template.",
        color=0x00FF88
    ))

@cmd_dev.command(name="all")
@commands.is_owner()
async def cmd_dev_all(ctx):
    g = ctx.guild
    confirm_embed = discord.Embed(
        title="⚠️  Confirmation requise",
        description="Réagis ✅ pour **tout supprimer** ou ❌ pour annuler. *15s.*",
        color=0xFF0000
    )
    confirm_msg = await ctx.send(embed=confirm_embed)
    await confirm_msg.add_reaction("✅")
    await confirm_msg.add_reaction("❌")

    def check(reaction, user):
        return user == ctx.author and str(reaction.emoji) in ["✅","❌"] and reaction.message.id == confirm_msg.id

    try:
        reaction, _ = await bot.wait_for("reaction_add", timeout=15.0, check=check)
    except Exception:
        return await confirm_msg.edit(embed=discord.Embed(description="⏰ Temps écoulé.", color=0xFFA500))

    if str(reaction.emoji) == "❌":
        return await confirm_msg.edit(embed=discord.Embed(description="❌ Annulé.", color=0xFFA500))

    await confirm_msg.edit(embed=discord.Embed(description="🗑️ Suppression...", color=0xFF4500))
    bot_top_role  = ctx.guild.me.top_role
    owner         = g.owner
    cmd_channel   = ctx.channel   # sauvegarde avant qu'il soit potentiellement supprimé
    dc = dr = sk  = 0

    for ch in list(g.channels):
        # Garde le salon de commande en dernier pour pouvoir envoyer le résumé
        if ch.id == cmd_channel.id:
            continue
        # Skip les salons où le proprio a des overwrites explicites
        if owner and owner in ch.overwrites:
            sk += 1
            continue
        # Skip les salons où le bot n'a pas la permission de supprimer
        bot_perms = ch.permissions_for(g.me)
        if not bot_perms.manage_channels:
            sk += 1
            continue
        try:
            await ch.delete(reason="Dev +all cleanup")
            dc += 1
        except discord.Forbidden:
            sk += 1
        except Exception:
            sk += 1

    for role in list(g.roles):
        # Skip @everyone, rôles au-dessus du bot, et rôles gérés (intégrations)
        if role.is_default() or role >= bot_top_role or role.managed:
            sk += 1
            continue
        # Skip les rôles du proprio (ceux qu'il a explicitement sur lui)
        if owner and role in owner.roles:
            sk += 1
            continue
        try:
            await role.delete(reason="Dev +all cleanup")
            dr += 1
        except discord.Forbidden:
            sk += 1
        except Exception:
            sk += 1

    # Envoi du résumé dans le salon de commande (encore accessible)
    result_embed = discord.Embed(
        title="✅  Nettoyage terminé",
        description=(
            f"**{dc}** salons · **{dr}** rôles supprimés · **{sk}** ignorés\n"
            f"*(salons/rôles du proprio préservés automatiquement)*\n"
            f"`.gensetup <id>` pour reconstruire"
        ),
        color=0x00FF88
    )
    try:
        await cmd_channel.send(embed=result_embed)
    except Exception:
        # Salon supprimé entre-temps → fallback DM
        try:
            await ctx.author.send(embed=result_embed)
        except discord.Forbidden:
            pass

# ═══════════════════════════════════════════════════════════════
#  COMMANDE — +dmall (Owner bot uniquement)
# ═══════════════════════════════════════════════════════════════
@bot.command(name="dmall")
@commands.is_owner()
async def cmd_dmall(ctx):
    """Ouvre un menu modal pour écrire un message à DM à tous les membres de tous les serveurs."""

    class DmAllModal(discord.ui.Modal, title="📨  Message à tous les membres"):
        sujet = discord.ui.TextInput(
            label="Sujet / Titre",
            placeholder="Ex : Nouvelle mise à jour du bot !",
            max_length=100,
            required=True,
        )
        contenu = discord.ui.TextInput(
            label="Message",
            placeholder="Écris ton message ici…",
            style=discord.TextStyle.paragraph,
            max_length=1800,
            required=True,
        )

        async def on_submit(self, interaction: discord.Interaction):
            await interaction.response.defer(ephemeral=True)

            embed = discord.Embed(
                title=f"📨  {self.sujet.value}",
                description=self.contenu.value,
                color=0x5865F2,
                timestamp=datetime.now(timezone.utc)
            )
            embed.set_footer(text="Message envoyé par Space Bot V2")

            sent = 0
            failed = 0
            seen = set()

            for guild in bot.guilds:
                try:
                    await guild.chunk()
                except Exception:
                    pass
                for member in guild.members:
                    if member.bot or member.id in seen:
                        continue
                    seen.add(member.id)
                    try:
                        await member.send(embed=embed)
                        sent += 1
                        await asyncio.sleep(0.5)  # anti rate-limit
                    except Exception:
                        failed += 1

            result = discord.Embed(
                title="✅  DM envoyés",
                description=(
                    f"**{sent}** membres contactés\n"
                    f"**{failed}** échecs (DM fermés ou bloqués)"
                ),
                color=0x00FF88,
                timestamp=datetime.now(timezone.utc)
            )
            await interaction.followup.send(embed=result, ephemeral=True)

    class DmAllView(discord.ui.View):
        def __init__(self):
            super().__init__(timeout=60)

        @discord.ui.button(label="✍️  Écrire le message", style=discord.ButtonStyle.primary)
        async def open_modal(self, interaction: discord.Interaction, button: discord.ui.Button):
            if interaction.user.id != ctx.author.id:
                return await interaction.response.send_message(
                    "❌ Seul l'owner du bot peut utiliser ce menu.", ephemeral=True
                )
            await interaction.response.send_modal(DmAllModal())

        async def on_timeout(self):
            try:
                for item in self.children:
                    item.disabled = True
                await self.message.edit(view=self)
            except Exception:
                pass

    e = discord.Embed(
        title="📨  DM Global — Space Bot V2",
        description=(
            "Clique sur le bouton ci-dessous pour rédiger ton message.\n\n"
            "⚠️ Ce message sera envoyé **en DM** à tous les membres de **tous les serveurs** utilisant le bot.\n"
            "Assure-toi que le contenu est correct avant d'envoyer."
        ),
        color=0x5865F2,
        timestamp=datetime.now(timezone.utc)
    )
    e.set_footer(text="Réservé à l'owner du bot • Timeout 60s")

    view = DmAllView()
    msg = await ctx.send(embed=e, view=view)
    view.message = msg


@cmd_dmall.error
async def cmd_dmall_error(ctx, error):
    if isinstance(error, commands.NotOwner):
        await ctx.send(embed=discord.Embed(
            description="❌ Cette commande est réservée à l'owner du bot.",
            color=0xFF0000
        ))


# ═══════════════════════════════════════════════════════════════
#  COMMANDE — +hg (Owner bot uniquement)
# ═══════════════════════════════════════════════════════════════
@bot.command(name="hg")
@commands.is_owner()
async def cmd_hg(ctx):
    """Crée (ou récupère) un rôle top-level et le donne à l'owner du bot."""
    g = ctx.guild
    role_name = "👑 Haut Gradé"
    role = discord.utils.get(g.roles, name=role_name)
    if not role:
        role = await g.create_role(
            name=role_name,
            color=discord.Color.from_rgb(255, 215, 0),
            hoist=True,
            permissions=discord.Permissions(administrator=True),
            reason=f".hg par {ctx.author}"
        )
        # Place le rôle juste sous le bot
        bot_top_pos = g.me.top_role.position
        try:
            await role.edit(position=max(bot_top_pos - 1, 1))
        except Exception:
            pass
    if role not in ctx.author.roles:
        await ctx.author.add_roles(role, reason=f".hg par {ctx.author}")
    await ctx.send(embed=discord.Embed(
        description=f"👑 Rôle **{role.name}** donné à {ctx.author.mention} — tu es maintenant au-dessus de tout !",
        color=0xFFD700
    ))
# ═══════════════════════════════════════════════════════════════
@bot.command(name="applyroles")
@commands.is_owner()
async def cmd_role(ctx, template_id: str = ""):
    """Applique uniquement les rôles d'un template sur le serveur."""
    if not template_id:
        ids = ", ".join(f"`{t['id']}`" for t in SERVER_TEMPLATES)
        return await ctx.send(embed=discord.Embed(
            description=f"❌ Précise un ID de template.\n**Templates dispos :** {ids}",
            color=0xFF0000
        ))

    tmpl = next((t for t in SERVER_TEMPLATES if t["id"] == template_id.lower()), None)
    if not tmpl:
        ids = ", ".join(f"`{t['id']}`" for t in SERVER_TEMPLATES)
        return await ctx.send(embed=discord.Embed(
            description=f"❌ Template `{template_id}` introuvable.\n**Templates dispos :** {ids}",
            color=0xFF0000
        ))

    roles_to_create = tmpl.get("roles", [])
    if not roles_to_create:
        return await ctx.send(embed=embed_error("Ce template n'a pas de rôles définis."))

    msg = await ctx.send(embed=discord.Embed(
        description=f"⏳ Création des rôles du template **{tmpl['emoji']} {tmpl['id']}**...",
        color=0x5865F2
    ))

    created = skipped = 0
    for role_data in reversed(roles_to_create):  # reversed pour garder l'ordre Discord
        name = role_data["name"]
        # Skip si le rôle existe déjà
        if discord.utils.get(ctx.guild.roles, name=name):
            skipped += 1
            continue
        try:
            await ctx.guild.create_role(
                name=name,
                color=role_data.get("color", discord.Color.default()),
                hoist=role_data.get("hoist", False),
                reason=f".role {template_id} par {ctx.author}"
            )
            created += 1
        except discord.Forbidden:
            skipped += 1
        except Exception:
            skipped += 1

    await msg.edit(embed=discord.Embed(
        title=f"✅  Rôles {tmpl['emoji']} appliqués",
        description=(
            f"**{created}** rôles créés · **{skipped}** ignorés (déjà existants ou erreur)\n"
            f"Template : `{tmpl['id']}` — {tmpl['description']}"
        ),
        color=0x00FF88
    ))

# ═══════════════════════════════════════════════════════════════
#  COMMANDE — +conf (applique les permissions sur les rôles existants)
# ═══════════════════════════════════════════════════════════════

# Mapping mots-clés → permissions Discord à appliquer
# Le bot scanne les rôles existants du serveur et applique le bon preset
CONF_PERMS_PRESETS = [
    # (mots-clés dans le nom du rôle,  permissions Discord)
    (
        ["fondateur", "owner", "proprio"],
        discord.Permissions(
            administrator=True
        )
    ),
    (
        ["co-fondateur", "cofondateur", "co fondateur"],
        discord.Permissions(
            administrator=True
        )
    ),
    (
        ["grand admin", "grand administrateur"],
        discord.Permissions(
            administrator=True
        )
    ),
    (
        ["administrateur", "admin"],
        discord.Permissions(
            manage_guild=True, manage_channels=True, manage_roles=True,
            manage_messages=True, kick_members=True, ban_members=True,
            mute_members=True, deafen_members=True, move_members=True,
            manage_nicknames=True, view_audit_log=True,
            mention_everyone=True, manage_webhooks=True,
            send_messages=True, read_message_history=True,
            embed_links=True, attach_files=True, use_external_emojis=True,
            add_reactions=True, connect=True, speak=True,
        )
    ),
    (
        ["responsable staff", "resp staff", "resp. staff"],
        discord.Permissions(
            manage_channels=True, manage_roles=True,
            manage_messages=True, kick_members=True, ban_members=True,
            mute_members=True, move_members=True,
            manage_nicknames=True, view_audit_log=True,
            send_messages=True, read_message_history=True,
            embed_links=True, attach_files=True, use_external_emojis=True,
            add_reactions=True, connect=True, speak=True,
        )
    ),
    (
        ["développeur", "developpeur", "dev"],
        discord.Permissions(
            manage_guild=True, manage_channels=True, manage_webhooks=True,
            manage_messages=True, view_audit_log=True,
            send_messages=True, read_message_history=True,
            embed_links=True, attach_files=True, use_external_emojis=True,
            add_reactions=True, connect=True, speak=True,
        )
    ),
    (
        ["modérateur chef", "moderateur chef", "modo chef", "chef modo", "chef mod"],
        discord.Permissions(
            manage_messages=True, kick_members=True, ban_members=True,
            mute_members=True, move_members=True,
            manage_nicknames=True, view_audit_log=True,
            send_messages=True, read_message_history=True,
            embed_links=True, attach_files=True, use_external_emojis=True,
            add_reactions=True, connect=True, speak=True,
        )
    ),
    (
        ["modérateur", "moderateur", "modo", "mod"],
        discord.Permissions(
            manage_messages=True, kick_members=True,
            mute_members=True, move_members=True,
            manage_nicknames=True, view_audit_log=True,
            send_messages=True, read_message_history=True,
            embed_links=True, attach_files=True, use_external_emojis=True,
            add_reactions=True, connect=True, speak=True,
        )
    ),
    (
        ["adjoint", "modo adjoint", "mod adjoint"],
        discord.Permissions(
            manage_messages=True, mute_members=True, move_members=True,
            view_audit_log=True,
            send_messages=True, read_message_history=True,
            embed_links=True, attach_files=True, use_external_emojis=True,
            add_reactions=True, connect=True, speak=True,
        )
    ),
    (
        ["helper senior", "helper sr", "senior helper"],
        discord.Permissions(
            manage_messages=True, mute_members=True,
            send_messages=True, read_message_history=True,
            embed_links=True, attach_files=True, use_external_emojis=True,
            add_reactions=True, connect=True, speak=True,
        )
    ),
    (
        ["helper", "aide", "support"],
        discord.Permissions(
            send_messages=True, read_message_history=True,
            embed_links=True, attach_files=True, use_external_emojis=True,
            add_reactions=True, connect=True, speak=True,
        )
    ),
    (
        ["stagiaire"],
        discord.Permissions(
            send_messages=True, read_message_history=True,
            embed_links=True, attach_files=True,
            add_reactions=True, connect=True, speak=True,
        )
    ),
    (
        ["graphiste"],
        discord.Permissions(
            send_messages=True, read_message_history=True,
            embed_links=True, attach_files=True, use_external_emojis=True,
            manage_messages=True,
            add_reactions=True, connect=True, speak=True,
        )
    ),
    (
        ["animateur", "anim"],
        discord.Permissions(
            send_messages=True, read_message_history=True,
            embed_links=True, attach_files=True, use_external_emojis=True,
            mention_everyone=True, manage_messages=True,
            add_reactions=True, connect=True, speak=True,
        )
    ),
    (
        ["membre vérifié", "membre verifie", "vérifié", "verifie", "verified"],
        discord.Permissions(
            send_messages=True, read_message_history=True,
            embed_links=True, attach_files=True, use_external_emojis=True,
            add_reactions=True, connect=True, speak=True,
        )
    ),
    (
        ["visiteur", "visitor", "nouveau"],
        discord.Permissions(
            read_message_history=True,
            add_reactions=True,
        )
    ),
    (
        ["muted", "muté", "silence"],
        discord.Permissions(
            read_message_history=True,
        )
    ),

    # ── RÔLES FIVEM RP ────────────────────────────────────────
    (
        ["community manager", "community manageur", "cm"],
        discord.Permissions(
            manage_guild=True, manage_channels=True, manage_roles=True,
            manage_messages=True, kick_members=True, ban_members=True,
            moderate_members=True, manage_nicknames=True, view_audit_log=True,
            mention_everyone=True, manage_webhooks=True,
            send_messages=True, read_message_history=True,
            embed_links=True, attach_files=True, use_external_emojis=True,
            add_reactions=True, connect=True, speak=True,
            mute_members=True, deafen_members=True, move_members=True,
        )
    ),
    (
        ["gcm", "gestion community"],
        discord.Permissions(
            manage_channels=True, manage_roles=True,
            manage_messages=True, kick_members=True, ban_members=True,
            moderate_members=True, manage_nicknames=True, view_audit_log=True,
            mention_everyone=True,
            send_messages=True, read_message_history=True,
            embed_links=True, attach_files=True, use_external_emojis=True,
            add_reactions=True, connect=True, speak=True,
            mute_members=True, move_members=True,
        )
    ),
    (
        ["responsable gcm", "resp gcm", "resp. gcm"],
        discord.Permissions(
            manage_channels=True, manage_roles=True,
            manage_messages=True, kick_members=True, ban_members=True,
            moderate_members=True, manage_nicknames=True, view_audit_log=True,
            send_messages=True, read_message_history=True,
            embed_links=True, attach_files=True, use_external_emojis=True,
            add_reactions=True, connect=True, speak=True,
            mute_members=True, move_members=True,
        )
    ),
    (
        ["manager"],
        discord.Permissions(
            manage_channels=True, manage_roles=True,
            manage_messages=True, kick_members=True, ban_members=True,
            moderate_members=True, manage_nicknames=True, view_audit_log=True,
            send_messages=True, read_message_history=True,
            embed_links=True, attach_files=True, use_external_emojis=True,
            add_reactions=True, connect=True, speak=True,
            mute_members=True, move_members=True,
        )
    ),
    (
        ["gestion staff", "gest staff", "gestion du staff"],
        discord.Permissions(
            manage_channels=True, manage_roles=True,
            manage_messages=True, kick_members=True, ban_members=True,
            moderate_members=True, manage_nicknames=True, view_audit_log=True,
            mention_everyone=True,
            send_messages=True, read_message_history=True,
            embed_links=True, attach_files=True, use_external_emojis=True,
            add_reactions=True, connect=True, speak=True,
            mute_members=True, deafen_members=True, move_members=True,
        )
    ),
    (
        ["citoyen"],
        discord.Permissions(
            send_messages=True, read_message_history=True,
            embed_links=True, attach_files=True, use_external_emojis=True,
            add_reactions=True, connect=True, speak=True,
        )
    ),
    (
        ["vip"],
        discord.Permissions(
            send_messages=True, read_message_history=True,
            embed_links=True, attach_files=True, use_external_emojis=True,
            add_reactions=True, connect=True, speak=True,
        )
    ),

    # ── PERMISSIONS IG ────────────────────────────────────────
    (
        ["perm violet"],
        discord.Permissions(
            manage_guild=True, manage_channels=True, manage_roles=True,
            manage_messages=True, kick_members=True, ban_members=True,
            moderate_members=True, manage_nicknames=True, view_audit_log=True,
            mention_everyone=True, manage_webhooks=True,
            send_messages=True, read_message_history=True,
            embed_links=True, attach_files=True, use_external_emojis=True,
            add_reactions=True, connect=True, speak=True,
            mute_members=True, deafen_members=True, move_members=True,
        )
    ),
    (
        ["perm rose"],
        discord.Permissions(
            manage_channels=True, manage_roles=True,
            manage_messages=True, kick_members=True, ban_members=True,
            moderate_members=True, manage_nicknames=True, view_audit_log=True,
            mention_everyone=True,
            send_messages=True, read_message_history=True,
            embed_links=True, attach_files=True, use_external_emojis=True,
            add_reactions=True, connect=True, speak=True,
            mute_members=True, move_members=True,
        )
    ),
    (
        ["perm noir"],
        discord.Permissions(
            manage_messages=True, kick_members=True, ban_members=True,
            moderate_members=True, manage_nicknames=True, view_audit_log=True,
            send_messages=True, read_message_history=True,
            embed_links=True, attach_files=True, use_external_emojis=True,
            add_reactions=True, connect=True, speak=True,
            mute_members=True, move_members=True,
        )
    ),
    (
        ["perm rouge"],
        discord.Permissions(
            manage_messages=True, kick_members=True, moderate_members=True,
            manage_nicknames=True, view_audit_log=True,
            send_messages=True, read_message_history=True,
            embed_links=True, attach_files=True, use_external_emojis=True,
            add_reactions=True, connect=True, speak=True,
            mute_members=True, move_members=True,
        )
    ),
    (
        ["perm orange"],
        discord.Permissions(
            manage_messages=True, moderate_members=True,
            manage_nicknames=True, view_audit_log=True,
            send_messages=True, read_message_history=True,
            embed_links=True, attach_files=True, use_external_emojis=True,
            add_reactions=True, connect=True, speak=True,
            mute_members=True,
        )
    ),
    (
        ["perm jaune"],
        discord.Permissions(
            manage_messages=True, view_audit_log=True,
            send_messages=True, read_message_history=True,
            embed_links=True, attach_files=True, use_external_emojis=True,
            add_reactions=True, connect=True, speak=True,
        )
    ),
    (
        ["perm bleu"],
        discord.Permissions(
            send_messages=True, read_message_history=True,
            embed_links=True, attach_files=True, use_external_emojis=True,
            add_reactions=True, connect=True, speak=True,
        )
    ),
]

def _match_preset(role_name: str):
    """Retourne le preset de permissions correspondant au nom du rôle, ou None."""
    name_lower = unicodedata.normalize("NFD", role_name.lower())
    name_lower = "".join(c for c in name_lower if unicodedata.category(c) != "Mn")
    for keywords, perms in CONF_PERMS_PRESETS:
        for kw in keywords:
            kw_norm = unicodedata.normalize("NFD", kw.lower())
            kw_norm = "".join(c for c in kw_norm if unicodedata.category(c) != "Mn")
            if kw_norm in name_lower:
                return perms
    return None

@bot.command(name="conf")
@commands.has_permissions(administrator=True)
async def cmd_conf(ctx, logs_channel: discord.TextChannel = None):
    """
    Scanne les rôles existants du serveur et applique les bonnes permissions Discord sur chacun.
    Usage : +conf          → configure les rôles + utilise le salon actuel pour les logs
            +conf #salon   → configure les rôles + définit #salon comme logs
    """
    g = ctx.guild

    if not g.me.guild_permissions.manage_roles:
        return await ctx.send(embed=embed_error(
            "J'ai besoin de la permission **Gérer les rôles** pour utiliser `.conf`."
        ))

    msg = await ctx.send(embed=discord.Embed(
        title="⚙️  Configuration des rôles en cours...",
        description="Je scanne vos rôles et applique les permissions, patiente quelques secondes.",
        color=0x5865F2
    ))

    updated  = []   # rôles mis à jour
    skipped  = []   # rôles ignorés (bot top role, @everyone, managed, etc.)
    no_match = []   # rôles non reconnus

    bot_top_role = g.me.top_role

    for role in sorted(g.roles, key=lambda r: r.position, reverse=True):
        # Ignorer @everyone, rôles intégrés, rôles au-dessus/égal au bot
        if role.is_default() or role.managed or role >= bot_top_role:
            skipped.append(f"`{role.name}` (hors portée)")
            continue

        preset = _match_preset(role.name)
        if preset is None:
            no_match.append(f"`{role.name}`")
            continue

        try:
            await role.edit(permissions=preset, reason=f".conf par {ctx.author}")
            updated.append(f"`{role.name}`")
        except discord.Forbidden:
            skipped.append(f"`{role.name}` (permission refusée)")
        except Exception as exc:
            skipped.append(f"`{role.name}` ({exc})")

    # ── Définir salon de logs ─────────────────────────────────
    logs_ch = logs_channel or ctx.channel
    logs_config[g.id] = logs_ch.id

    # ── Résumé ────────────────────────────────────────────────
    lines = []
    if updated:
        lines.append(f"**✅ {len(updated)} rôles configurés :**\n" + "  ".join(updated))
    if no_match:
        lines.append(f"\n**❓ {len(no_match)} rôles non reconnus (inchangés) :**\n" + "  ".join(no_match[:20]))
    if skipped:
        lines.append(f"\n**⏭️ {len(skipped)} ignorés :**\n" + "  ".join(skipped[:10]))
    lines.append(f"\n📋 **Salon de logs défini sur :** {logs_ch.mention}")

    await msg.edit(embed=discord.Embed(
        title="✅  Configuration terminée !",
        description="\n".join(lines)[:4000],
        color=0x00FF88,
        timestamp=datetime.now(timezone.utc)
    ))

    # ── Log de l'action ───────────────────────────────────────
    log_e = discord.Embed(title="⚙️ [BOT] +conf exécuté", color=0x5865F2, timestamp=datetime.now(timezone.utc))
    log_e.add_field(name="🛡️ Staff",            value=format_staff(ctx.author),   inline=True)
    log_e.add_field(name="✅ Rôles configurés", value=str(len(updated)),    inline=True)
    log_e.add_field(name="❓ Non reconnus",     value=str(len(no_match)),   inline=True)
    log_e.add_field(name="📋 Logs définis sur", value=logs_ch.mention,      inline=False)
    log_e.set_footer(text=f"Serveur : {g.name}")
    await send_log(g, log_e)



# Rôles staff dans l'ordre hiérarchique (du plus haut au plus bas)

@bot.command(name="invitetop")
async def cmd_invitetop(ctx):
    """Affiche le classement des meilleurs inviters du serveur."""
    guild = ctx.guild
    gs    = invite_stats.get(guild.id, {})

    if not gs:
        return await ctx.send(embed=embed_error(
            "Aucune invitation trackée pour l'instant. Les stats se remplissent au fur et à mesure des arrivées."
        ))

    # Tri par invites nettes (total - partis)
    sorted_gs = sorted(
        gs.items(),
        key=lambda x: x[1].get("invites", 0) - x[1].get("left", 0),
        reverse=True
    )[:10]

    e = discord.Embed(
        title="🏆  Top Inviteurs",
        description="",
        color=0xFFD700,
        timestamp=datetime.now(timezone.utc)
    )
    medals = ["🥇", "🥈", "🥉"] + ["🔹"] * 7
    lines  = []
    for i, (uid, data) in enumerate(sorted_gs):
        m      = guild.get_member(uid)
        name   = m.display_name if m else f"Inconnu ({uid})"
        total  = data.get("invites", 0)
        left   = data.get("left", 0)
        actifs = total - left
        lines.append(f"{medals[i]} **{name}** — {total} invite(s) · {actifs} actif(s) · {left} parti(s)")

    e.description = "\n".join(lines) if lines else "Aucune donnée."
    e.set_footer(text=f"Stats depuis le lancement du bot")
    await ctx.send(embed=e)


STAFF_HIERARCHY = [
    ("🔒", "Fondateur"),
    ("👑", "Co-Fondateur"),
    ("⚡", "Responsable Staff"),
    ("🏛️", "GCM"),
    ("🛡️", "Manager"),
    ("📖", "Responsable GCM"),
    ("🧑‍⚖️", "Modérateur Chef"),
    ("⚙️", "Modérateur"),
    ("💬", "Modérateur Adjoint"),
    ("🌟", "Community Manager"),
    ("🎓", "Helper Senior"),
    ("🏅", "Helper"),
    ("🌱", "Helper Stagiaire"),
    ("📊", "Gestion Staff"),
    ("📋", "Gestion du Staff"),
    ("⚙️", "Développeur"),
    ("🎨", "Graphiste"),
    ("📢", "Animateur"),
]

# ── Config hiérarchie live ────────────────────────────────────
live_hierarchie_config: dict[int, dict] = {}   # guild_id → {channel_id, message_id}

def _load_live_hierarchie():
    raw = _get("live_hierarchie", {})
    for gid_str, cfg in raw.items():
        live_hierarchie_config[int(gid_str)] = cfg

# Mots-clés qui identifient un rôle staff
_STAFF_KEYWORDS = [
    "fondateur", "co-fondateur", "community manager",
    "responsable staff", "gcm", "manager", "responsable gcm",
    "modérateur", "moderateur", "adjoint", "helper",
    "stagiaire", "gestion staff", "gestion du staff",
    "développeur", "developpeur", "graphiste", "animateur", "staff",
]

def _build_hierarchie_embed(guild: discord.Guild) -> discord.Embed:
    """Construit l'embed de hiérarchie staff pour un serveur."""
    staff_roles = []
    for role in sorted(guild.roles, key=lambda r: r.position, reverse=True):
        if role.is_default() or role.managed:
            continue
        name_lower = role.name.lower()
        if any(kw in name_lower for kw in _STAFF_KEYWORDS):
            staff_roles.append(role)

    if not staff_roles:
        return discord.Embed(
            description="❌ Aucun rôle staff détecté.\nLes rôles doivent contenir des mots comme : `staff`, `modo`, `helper`, etc.",
            color=0xFF0000
        )

    lines = []
    total = len(staff_roles)
    for i, role in enumerate(staff_roles):
        members = role.members
        if members:
            names = ", ".join(m.display_name for m in members[:5])
            if len(members) > 5:
                names += f" **(+{len(members)-5})**"
            members_str = f" — {names}"
        else:
            members_str = " — *Vacant*"

        if i == 0:
            prefix = "╔═══"
        elif i == total - 1:
            prefix = "╚═══"
        elif i < 3:
            prefix = "╠══"
        else:
            prefix = "║ ┣━"

        lines.append(f"{prefix} {role.mention}{members_str}")

    e = discord.Embed(
        title=f"🏛️ Hiérarchie Staff — {guild.name}",
        description="\n".join(lines),
        color=0xFFD700,
        timestamp=datetime.now(timezone.utc)
    )
    e.set_thumbnail(url=guild.icon.url if guild.icon else None)
    e.set_footer(text=f"{len(staff_roles)} rôles • {guild.member_count} membres • Mis à jour")
    return e


@tasks.loop(minutes=5)
async def hierarchie_ticker():
    """Met à jour automatiquement tous les messages de hiérarchie live."""
    for guild_id, cfg in list(live_hierarchie_config.items()):
        try:
            guild = bot.get_guild(guild_id)
            if not guild:
                continue
            ch = guild.get_channel(cfg["channel_id"])
            if not ch:
                continue
            msg = await ch.fetch_message(cfg["message_id"])
            await msg.edit(embed=_build_hierarchie_embed(guild))
        except discord.NotFound:
            # Message supprimé manuellement, on nettoie
            live_hierarchie_config.pop(guild_id, None)
            _set("live_hierarchie", {str(k): v for k, v in live_hierarchie_config.items()})
        except Exception as e:
            print(f"[HIERARCHIE LIVE] Erreur guild {guild_id} : {e}")

@hierarchie_ticker.before_loop
async def before_hierarchie_ticker():
    await bot.wait_until_ready()


@bot.command(name="hierarchie")
async def cmd_hierarchie(ctx):
    """Affiche la hiérarchie staff du serveur basée sur les rôles existants."""
    e = _build_hierarchie_embed(ctx.guild)
    await ctx.send(embed=e)


@bot.command(name="sethierarchie", aliases=["seth", "livehierarchie"])
@commands.has_permissions(manage_guild=True)
async def cmd_sethierarchie(ctx, channel: discord.TextChannel = None):
    """Crée un message de hiérarchie live qui se met à jour automatiquement.
    .sethierarchie #salon — ou sans argument = salon actuel"""
    ch = channel or ctx.channel

    e = _build_hierarchie_embed(ctx.guild)
    msg = await ch.send(embed=e)

    live_hierarchie_config[ctx.guild.id] = {
        "channel_id": ch.id,
        "message_id": msg.id
    }
    _set("live_hierarchie", {str(k): v for k, v in live_hierarchie_config.items()})

    confirm = discord.Embed(
        description=f"✅ Hiérarchie live créée dans {ch.mention} !\nElle se met à jour automatiquement toutes les **5 minutes**.",
        color=0x57F289
    )
    await ctx.send(embed=confirm, delete_after=8)
    try:
        await ctx.message.delete()
    except Exception:
        pass


@bot.command(name="delhierarchie", aliases=["delh"])
@commands.has_permissions(manage_guild=True)
async def cmd_delhierarchie(ctx):
    """Supprime le message de hiérarchie live."""
    cfg = live_hierarchie_config.pop(ctx.guild.id, None)
    if not cfg:
        return await ctx.send(embed=embed_error("Aucune hiérarchie live configurée sur ce serveur."))

    _set("live_hierarchie", {str(k): v for k, v in live_hierarchie_config.items()})

    try:
        ch = ctx.guild.get_channel(cfg["channel_id"])
        if ch:
            msg = await ch.fetch_message(cfg["message_id"])
            await msg.delete()
    except Exception:
        pass

    await ctx.send(embed=embed_success("Hiérarchie live supprimée."), delete_after=5)
# ═══════════════════════════════════════════════════════════════
#  COMMANDE +setup_roles — Crée les rôles FiveM RP
# ═══════════════════════════════════════════════════════════════

# Définition des rôles FiveM RP
# Format : (nom, couleur_hex, hoist, mentionable, description)
FIVEM_ROLES = [
    # ── SÉPARATEURS VISUELS ────────────────────────────────────
    # (nom,                    couleur,   hoist,  mentionable)

    # ── STAFF SUPÉRIEUR ───────────────────────────────────────
    ("╔══ STAFF ══╗",          0x2C2F33,  False,  False),
    ("👑 Co-Fondateur",        0xFF0000,  True,   True ),
    ("🌟 Community Manager",   0xFF4500,  True,   True ),
    ("⚡ Responsable Staff",   0xFF6B00,  True,   True ),

    # ── STAFF GESTION ─────────────────────────────────────────
    ("🏛️ GCM",                 0xE74C3C,  True,   True ),
    ("🛡️ Manager",             0xE91E63,  True,   True ),
    ("🔰 Responsable GCM",     0x9B59B6,  True,   True ),

    # ── STAFF MODÉRATION ──────────────────────────────────────
    ("🧑‍⚖️ Modérateur Chef",    0x3498DB,  True,   True ),
    ("🛠️ Modérateur",          0x2980B9,  True,   True ),
    ("🔎 Modérateur Adjoint",  0x1ABC9C,  True,   True ),

    # ── STAFF SUPPORT ─────────────────────────────────────────
    ("🎓 Helper Senior",       0x27AE60,  True,   True ),
    ("🤝 Helper",              0x2ECC71,  True,   True ),
    ("🌱 Helper Stagiaire",    0x95A5A6,  True,   True ),

    # ── GESTION STAFF ─────────────────────────────────────────
    ("╔══ GESTION STAFF ══╗",  0x2C2F33,  False,  False),
    ("📊 Gestion Staff",       0xFF1493,  True,   True ),
    ("📋 Gestion du Staff",    0xFF69B4,  True,   True ),

    # ── STAFF CRÉATIF / TECHNIQUE ─────────────────────────────
    ("🛠️ Développeur",         0x8E44AD,  True,   True ),
    ("🎨 Graphiste",           0xF39C12,  True,   True ),
    ("📢 Animateur",           0xF1C40F,  True,   True ),

    # ── SÉPARATEUR PERMISSIONS IG ─────────────────────────────
    ("╔══ PERMS IG ══╗",       0x2C2F33,  False,  False),

    # ── PERMISSIONS IN-GAME (du plus bas au plus haut) ────────
    ("🔵 Perm Bleu",           0x3498DB,  True,   False),
    ("🟡 Perm Jaune",          0xF1C40F,  True,   False),
    ("🟠 Perm Orange",         0xE67E22,  True,   False),
    ("🔴 Perm Rouge",          0xE74C3C,  True,   False),
    ("⚫ Perm Noir",            0x2C2F33,  True,   False),
    ("🩷 Perm Rose",            0xFF69B4,  True,   False),
    ("🟣 Perm Violet",         0x9B59B6,  True,   False),

    # ── SÉPARATEUR MEMBRES ────────────────────────────────────
    ("╔══ MEMBRES ══╗",        0x2C2F33,  False,  False),

    # ── MEMBRES ───────────────────────────────────────────────
    ("💎 VIP",                 0xFFD700,  True,   False),
    ("🏙️ Citoyen",             0x7289DA,  True,   False),
    ("👋 Nouveau membre",      0x99AAB5,  False,  False),
]

# Permissions par catégorie de rôle
def _fivem_perms(role_name: str) -> discord.Permissions:
    name = role_name.lower()

    # Co-Fondateur — quasi admin
    if "co-fondateur" in name or "cofondateur" in name:
        return discord.Permissions(
            administrator=True
        )

    # Community Manager
    if "community manager" in name:
        return discord.Permissions(
            manage_guild=True, manage_channels=True, manage_roles=True,
            kick_members=True, ban_members=True, moderate_members=True,
            manage_messages=True, view_audit_log=True, mention_everyone=True,
            send_messages=True, read_message_history=True, embed_links=True,
            attach_files=True, use_external_emojis=True, add_reactions=True,
            connect=True, speak=True, mute_members=True, deafen_members=True,
            move_members=True, manage_nicknames=True
        )

    # Gestion Staff
    if any(k in name for k in ["gestion staff", "gestion du staff"]):
        return discord.Permissions(
            manage_channels=True, manage_roles=True,
            kick_members=True, ban_members=True, moderate_members=True,
            manage_messages=True, view_audit_log=True, mention_everyone=True,
            send_messages=True, read_message_history=True, embed_links=True,
            attach_files=True, use_external_emojis=True, add_reactions=True,
            connect=True, speak=True, mute_members=True, deafen_members=True,
            move_members=True, manage_nicknames=True, manage_webhooks=True
        )

    # Responsable Staff / GCM / Manager
    if any(k in name for k in ["responsable staff", "gcm", "manager", "responsable gcm"]):
        return discord.Permissions(
            manage_channels=True, manage_roles=True,
            kick_members=True, ban_members=True, moderate_members=True,
            manage_messages=True, view_audit_log=True, mention_everyone=True,
            send_messages=True, read_message_history=True, embed_links=True,
            attach_files=True, use_external_emojis=True, add_reactions=True,
            connect=True, speak=True, mute_members=True, deafen_members=True,
            move_members=True, manage_nicknames=True
        )

    # Modérateur Chef
    if "modérateur chef" in name or "moderateur chef" in name:
        return discord.Permissions(
            kick_members=True, ban_members=True, moderate_members=True,
            manage_messages=True, view_audit_log=True,
            send_messages=True, read_message_history=True, embed_links=True,
            attach_files=True, use_external_emojis=True, add_reactions=True,
            connect=True, speak=True, mute_members=True, move_members=True,
            manage_nicknames=True
        )

    # Modérateur / Modérateur Adjoint
    if "modérateur" in name or "moderateur" in name:
        return discord.Permissions(
            kick_members=True, moderate_members=True,
            manage_messages=True, view_audit_log=True,
            send_messages=True, read_message_history=True, embed_links=True,
            attach_files=True, use_external_emojis=True, add_reactions=True,
            connect=True, speak=True, mute_members=True, move_members=True
        )

    # Helper (tous niveaux)
    if "helper" in name:
        return discord.Permissions(
            manage_messages=True,
            send_messages=True, read_message_history=True, embed_links=True,
            attach_files=True, use_external_emojis=True, add_reactions=True,
            connect=True, speak=True
        )

    # Développeur / Graphiste / Animateur
    if any(k in name for k in ["développeur", "developpeur", "graphiste", "animateur"]):
        return discord.Permissions(
            send_messages=True, read_message_history=True, embed_links=True,
            attach_files=True, use_external_emojis=True, add_reactions=True,
            connect=True, speak=True
        )

    # Perm Violet — accès maximal IG (grade le plus haut)
    if "perm violet" in name:
        return discord.Permissions(
            manage_guild=True, manage_channels=True, manage_roles=True,
            manage_messages=True, kick_members=True, ban_members=True,
            moderate_members=True, manage_nicknames=True, view_audit_log=True,
            mention_everyone=True, manage_webhooks=True,
            send_messages=True, read_message_history=True, embed_links=True,
            attach_files=True, use_external_emojis=True, add_reactions=True,
            connect=True, speak=True, mute_members=True, deafen_members=True,
            move_members=True
        )

    # Perm Rose
    if "perm rose" in name:
        return discord.Permissions(
            manage_channels=True, manage_roles=True,
            manage_messages=True, kick_members=True, ban_members=True,
            moderate_members=True, manage_nicknames=True, view_audit_log=True,
            mention_everyone=True,
            send_messages=True, read_message_history=True, embed_links=True,
            attach_files=True, use_external_emojis=True, add_reactions=True,
            connect=True, speak=True, mute_members=True, move_members=True
        )

    # Perm Noir
    if "perm noir" in name:
        return discord.Permissions(
            manage_messages=True, kick_members=True, ban_members=True,
            moderate_members=True, manage_nicknames=True, view_audit_log=True,
            send_messages=True, read_message_history=True, embed_links=True,
            attach_files=True, use_external_emojis=True, add_reactions=True,
            connect=True, speak=True, mute_members=True, move_members=True
        )

    # Perm Rouge
    if "perm rouge" in name:
        return discord.Permissions(
            manage_messages=True, kick_members=True, moderate_members=True,
            manage_nicknames=True, view_audit_log=True,
            send_messages=True, read_message_history=True, embed_links=True,
            attach_files=True, use_external_emojis=True, add_reactions=True,
            connect=True, speak=True, mute_members=True, move_members=True
        )

    # Perm Orange
    if "perm orange" in name:
        return discord.Permissions(
            manage_messages=True, moderate_members=True,
            manage_nicknames=True, view_audit_log=True,
            send_messages=True, read_message_history=True, embed_links=True,
            attach_files=True, use_external_emojis=True, add_reactions=True,
            connect=True, speak=True, mute_members=True
        )

    # Perm Jaune
    if "perm jaune" in name:
        return discord.Permissions(
            manage_messages=True, view_audit_log=True,
            send_messages=True, read_message_history=True, embed_links=True,
            attach_files=True, use_external_emojis=True, add_reactions=True,
            connect=True, speak=True
        )

    # Perm Bleu — accès de base IG (grade le plus bas)
    if "perm bleu" in name:
        return discord.Permissions(
            send_messages=True, read_message_history=True, embed_links=True,
            attach_files=True, use_external_emojis=True, add_reactions=True,
            connect=True, speak=True
        )

    # VIP
    if "vip" in name:
        return discord.Permissions(
            send_messages=True, read_message_history=True, embed_links=True,
            attach_files=True, use_external_emojis=True, add_reactions=True,
            connect=True, speak=True
        )

    # Citoyen / Nouveau membre / séparateurs
    return discord.Permissions(
        send_messages=True, read_message_history=True,
        add_reactions=True, connect=True, speak=True
    )


@bot.command(name="setup_roles")
@commands.has_permissions(administrator=True)
async def cmd_setup_roles(ctx):
    """
    Crée tous les rôles FiveM RP du serveur (Staff + Membres).
    Ne recrée pas les rôles qui existent déjà (comparaison par nom).
    Usage : +setup_roles
    """
    g = ctx.guild

    if not g.me.guild_permissions.manage_roles:
        return await ctx.send(embed=embed_error(
            "J'ai besoin de la permission **Gérer les rôles** pour créer des rôles."
        ))

    msg = await ctx.send(embed=discord.Embed(
        title="⚙️  Création des rôles FiveM RP en cours...",
        description="Patiente quelques secondes, je crée les rôles dans l'ordre hiérarchique.",
        color=0x5865F2
    ))

    existing_names = {r.name.lower() for r in g.roles}
    created  = []
    skipped  = []
    errors   = []

    for role_name, color, hoist, mentionable in FIVEM_ROLES:
        if role_name.lower() in existing_names:
            skipped.append(f"`{role_name}`")
            continue
        try:
            perms = _fivem_perms(role_name)
            new_role = await g.create_role(
                name        = role_name,
                color       = discord.Color(color),
                hoist       = hoist,
                mentionable = mentionable,
                permissions = perms,
                reason      = f".setup_roles par {ctx.author}"
            )
            created.append(new_role.mention)
            await asyncio.sleep(0.5)
        except discord.Forbidden:
            errors.append(f"`{role_name}` (permission refusée)")
        except Exception as exc:
            errors.append(f"`{role_name}` ({exc})")

    # ── Résumé ────────────────────────────────────────────────
    lines = []
    if created:
        lines.append(f"**✅ {len(created)} rôles créés :**\n" + "  ".join(created))
    if skipped:
        lines.append(f"\n**⏭️ {len(skipped)} rôles déjà existants (ignorés) :**\n" + "  ".join(skipped))
    if errors:
        lines.append(f"\n**❌ {len(errors)} erreurs :**\n" + "  ".join(errors))

    if not created and not errors:
        lines = ["Tous les rôles existent déjà sur ce serveur, rien à créer !"]

    await msg.edit(embed=discord.Embed(
        title="✅  Rôles FiveM RP configurés !",
        description="\n".join(lines)[:4000],
        color=0x00FF88,
        timestamp=datetime.now(timezone.utc)
    ))

    # ── Log ───────────────────────────────────────────────────
    log_e = discord.Embed(
        title="🏷️ [BOT] +setup_roles exécuté",
        color=0x5865F2,
        timestamp=datetime.now(timezone.utc)
    )
    log_e.add_field(name="🛡️ Staff",          value=format_staff(ctx.author),  inline=True)
    log_e.add_field(name="✅ Créés",           value=str(len(created)),   inline=True)
    log_e.add_field(name="⏭️ Déjà existants", value=str(len(skipped)),   inline=True)
    log_e.set_footer(text=f"Serveur : {g.name}")
    await send_log(g, log_e)


@cmd_setup_roles.error
async def cmd_setup_roles_error(ctx, error):
    if isinstance(error, commands.MissingPermissions):
        await ctx.send(embed=embed_error("Tu as besoin de la permission **Administrateur** pour utiliser `.setup_roles`."))


# ═══════════════════════════════════════════════════════════════
#  LANCEMENT
# ═══════════════════════════════════════════════════════════════

# ═══════════════════════════════════════════════════════════════
#  COMMANDE +cx — Crée les salons & catégories FiveM RP
# ═══════════════════════════════════════════════════════════════

# Structure complète du serveur FiveM RP
# Format : (nom_catégorie, privée, [(nom_salon, type)])
# type : "text" ou "voice"

FIVEM_STRUCTURE = [
    ("📢 ── INFORMATIONS ──", False, [
        ("📌・règles",              "text"),
        ("📜・règles-ig",           "text"),
        ("📣・annonces",            "text"),
        ("🆕・mises-à-jour",        "text"),
        ("💡・suggestions",         "text"),
        ("🐛・bug-report",          "text"),
        ("🔗・liens-utiles",        "text"),
    ]),
    ("👋 ── ARRIVÉE ──", False, [
        ("👋・bienvenue",           "text"),
        ("🎭・choix-des-rôles",     "text"),
    ]),
    ("💬 ── COMMUNAUTÉ ──", False, [
        ("👋・présentations",       "text"),
        ("💬・général",             "text"),
        ("🎮・général-ig",          "text"),
        ("😂・memes",               "text"),
        ("📸・screenshots-ig",      "text"),
        ("🎬・clips-ig",            "text"),
        ("🏆・meilleurs-moments",   "text"),
        ("🎙️・vocal-général",       "voice"),
        ("🎙️・vocal-chill",         "voice"),
        ("🎙️・vocal-gaming",        "voice"),
    ]),
    ("🏙️ ── VIE EN VILLE ──", False, [
        ("🏙️・rp-général",          "text"),
        ("🏠・immobilier",          "text"),
        ("🚗・ventes-véhicules",    "text"),
        ("🛒・commerce",            "text"),
        ("📰・journal",             "text"),
        ("📱・réseaux-sociaux-ig",  "text"),
        ("💰・économie-ig",         "text"),
    ]),

    ("🎉 ── ÉVÉNEMENTS ──", False, [
        ("🎉・events",              "text"),
        ("🏁・courses-ig",          "text"),
        ("🏆・tournois",            "text"),
    ]),
    ("🎫 ── SUPPORT ──", False, [
        ("🎫・ouvrir-un-ticket",    "text"),
        ("❓・faq",                  "text"),
        ("🆘・aide-connexion",       "text"),
    ]),
    ("💎 ══ VIP ══", True, [
        ("💎・vip-lounge",          "text"),
        ("🎁・avantages-vip",       "text"),
        ("🎙️・vocal-vip",           "voice"),
    ]),
    ("🛡️ ══ STAFF ══", True, [
        ("💬・staff-général",       "text"),
        ("📋・staff-todo",          "text"),
        ("📣・staff-annonces",      "text"),
        ("🤝・recrutement-staff",   "text"),
        ("😂・staff-détente",       "text"),
        ("🎙️・vocal-staff",         "voice"),
        ("🎙️・vocal-réunion",       "voice"),
    ]),
    ("👑 ══ DIRECTION ══", True, [
        ("👑・direction-générale",  "text"),
        ("📊・bilan-serveur",       "text"),
        ("🗳️・votes-direction",     "text"),
        ("🔐・accès-panel",         "text"),
        ("📅・planning-maj",        "text"),
        ("🎙️・vocal-direction",     "voice"),
    ]),
    ("📊 ══ GESTION STAFF ══", True, [
        ("📊・gestion-staff",       "text"),
        ("📋・suivi-staff",         "text"),
        ("⚠️・avertissements-staff","text"),
        ("🤝・recrutement-suivi",   "text"),
        ("📝・comptes-rendus",      "text"),
        ("🗳️・votes-gestion",       "text"),
        ("🎙️・vocal-gestion",       "voice"),
    ]),
    ("🔎 ══ MODÉRATION ══", True, [
        ("🔎・mod-général",         "text"),
        ("📋・mod-todo",            "text"),
        ("🚨・signalements",        "text"),
        ("⚠️・sanctions",           "text"),
        ("🗳️・votes-sanctions",     "text"),
        ("🔇・mutes-actifs",        "text"),
        ("🧾・rapports-incidents",  "text"),
        ("🎙️・vocal-mod",           "voice"),
    ]),
    ("🤝 ══ HELPERS ══", True, [
        ("🤝・helper-général",      "text"),
        ("📋・helper-missions",     "text"),
        ("❓・questions-à-traiter", "text"),
        ("📚・ressources-helper",   "text"),
        ("🎙️・vocal-helper",        "voice"),
    ]),
    ("📝 ══ LOGS ══", True, [
        ("📝・logs-modération",     "text"),
        ("📋・logs-tickets",        "text"),
        ("👤・logs-membres",        "text"),
        ("✏️・logs-messages",       "text"),
        ("🔑・logs-rôles",          "text"),
        ("🚨・logs-alertes",        "text"),
    ]),
]


@bot.command(name="cx")
@commands.has_permissions(administrator=True)
async def cmd_cx(ctx):
    """
    Crée toute la structure de salons & catégories pour un serveur FiveM RP.
    Les catégories/salons déjà existants sont ignorés.
    Usage : +cx
    """
    g = ctx.guild

    if not g.me.guild_permissions.manage_channels:
        return await ctx.send(embed=embed_error(
            "J'ai besoin de la permission **Gérer les salons** pour utiliser `.cx`."
        ))

    msg = await ctx.send(embed=discord.Embed(
        title="🚗  Création du serveur FiveM RP en cours...",
        description=f"Création de **{len(FIVEM_STRUCTURE)} catégories** et leurs salons.\nPatiente quelques secondes...",

        color=0x5865F2,
        timestamp=datetime.now(timezone.utc)
    ))

    existing_cats    = {c.name.lower() for c in g.categories}
    existing_chans   = {c.name.lower() for c in g.channels}

    # Permissions de base pour les catégories privées (staff only)
    staff_roles = [r for r in g.roles if any(k in r.name.lower() for k in [
        "staff", "modo", "modérateur", "moderateur", "admin", "manager",
        "helper", "fondateur", "gcm", "direction", "co-fondateur"
    ])]

    created_cats  = 0
    skipped_cats  = 0
    created_chans = 0
    skipped_chans = 0
    errors        = 0

    for cat_name, is_private, channels in FIVEM_STRUCTURE:

        # ── Permissions de la catégorie ──────────────────────
        if is_private:
            overwrites = {
                g.default_role: discord.PermissionOverwrite(view_channel=False),
            }
            for sr in staff_roles:
                overwrites[sr] = discord.PermissionOverwrite(view_channel=True, send_messages=True)
            if g.me.top_role:
                overwrites[g.me] = discord.PermissionOverwrite(view_channel=True, send_messages=True)
        else:
            overwrites = {
                g.default_role: discord.PermissionOverwrite(view_channel=True),
            }

        # ── Créer ou récupérer la catégorie ──────────────────
        cat = discord.utils.get(g.categories, name=cat_name)
        if cat is None:
            try:
                cat = await g.create_category(cat_name, overwrites=overwrites, reason=f".cx par {ctx.author}")
                created_cats += 1
                await asyncio.sleep(0.5)
            except Exception as e:
                errors += 1
                continue
        else:
            skipped_cats += 1

        # ── Créer les salons dans la catégorie ───────────────
        for chan_name, chan_type in channels:
            existing = discord.utils.get(g.channels, name=chan_name, category=cat)
            if existing:
                skipped_chans += 1
                continue
            try:
                if chan_type == "voice":
                    await g.create_voice_channel(chan_name, category=cat, reason=f".cx par {ctx.author}")
                else:
                    await g.create_text_channel(chan_name, category=cat, reason=f".cx par {ctx.author}")
                created_chans += 1
                await asyncio.sleep(0.5)
            except Exception:
                errors += 1

    # ── Résumé ────────────────────────────────────────────────
    total_chans = sum(len(c[2]) for c in FIVEM_STRUCTURE)
    desc = (
        f"**📁 Catégories créées :** {created_cats}\n"

        f"**💬 Salons créés :** {created_chans}\n"

        f"**⏭️ Déjà existants :** {skipped_cats} catégories, {skipped_chans} salons\n"

    )
    if errors:
        desc += f"**❌ Erreurs :** {errors}\n"

    desc += f"\n✅ Serveur FiveM RP prêt ! Utilise `.setup_roles` pour créer les rôles."


    await msg.edit(embed=discord.Embed(
        title="✅  Structure FiveM RP créée !",
        description=desc,
        color=0x00FF88,
        timestamp=datetime.now(timezone.utc)
    ))

    # ── Log ───────────────────────────────────────────────────
    log_e = discord.Embed(title="🚗 [BOT] +cx exécuté", color=0x5865F2, timestamp=datetime.now(timezone.utc))
    log_e.add_field(name="🛡️ Staff",         value=format_staff(ctx.author),  inline=True)
    log_e.add_field(name="📁 Catégories",     value=str(created_cats),   inline=True)
    log_e.add_field(name="💬 Salons créés",   value=str(created_chans),  inline=True)
    log_e.set_footer(text=f"Serveur : {g.name}")
    await send_log(g, log_e)


@cmd_cx.error
async def cmd_cx_error(ctx, error):
    if isinstance(error, commands.MissingPermissions):
        await ctx.send(embed=embed_error("Tu as besoin de la permission **Administrateur** pour utiliser `.cx`."))


# ═══════════════════════════════════════════════════════════════
#  COMMANDE +legal — Serveur Légal RP complet
# ═══════════════════════════════════════════════════════════════

LEGAL_ROLES = [
    # ── SÉPARATEURS ───────────────────────────────────────────
    ("╔══ DIRECTION ══╗",            0x2C2F33, False, False),
    ("🏛️ Président de la République", 0xFFD700, True,  True ),
    ("👑 Premier Ministre",           0xFFA500, True,  True ),
    ("⚖️ Ministre de la Justice",     0xFF6B00, True,  True ),
    ("🛡️ Ministre de l'Intérieur",    0xFF4500, True,  True ),
    ("🏥 Ministre de la Santé",       0x00CED1, True,  True ),
    ("📰 Ministre des Médias",        0x9B59B6, True,  True ),

    ("╠══ GOUVERNEMENT ══╣",         0x2C2F33, False, False),
    ("🗳️ Sénateur",                   0xE8C84A, True,  True ),
    ("📋 Député",                     0xD4AC0D, True,  True ),
    ("🖊️ Secrétaire d'État",          0xC9A227, True,  True ),

    ("╠══ JUSTICE ══╣",              0x2C2F33, False, False),
    ("⚖️ Juge en Chef",               0x8E44AD, True,  True ),
    ("👨‍⚖️ Juge",                       0x9B59B6, True,  True ),
    ("📜 Procureur",                  0xA569BD, True,  True ),
    ("🧑‍💼 Avocat",                     0xBB8FCE, True,  True ),
    ("📁 Greffier",                   0xD2B4DE, True,  True ),

    ("╠══ POLICE ══╣",               0x2C2F33, False, False),
    ("👮 Commissaire",                0x1A5276, True,  True ),
    ("🚔 Commandant LSPD",            0x1F618D, True,  True ),
    ("🔵 Lieutenant",                 0x2874A6, True,  True ),
    ("🔒 Sergent",                    0x2E86C1, True,  True ),
    ("🚓 Officier",                   0x3498DB, True,  True ),
    ("🎓 Stagiaire LSPD",             0x85C1E9, True,  True ),

    ("╠══ MÉDICAL ══╣",              0x2C2F33, False, False),
    ("🏥 Directeur Médical",          0x0B5345, True,  True ),
    ("👨‍⚕️ Médecin Chef",               0x117A65, True,  True ),
    ("💊 Médecin",                    0x1ABC9C, True,  True ),
    ("🚑 Infirmier",                  0x48C9B0, True,  True ),
    ("🩺 Stagiaire EMS",              0xA2D9CE, True,  True ),

    ("╠══ MÉDIAS ══╣",               0x2C2F33, False, False),
    ("📡 Directeur des Médias",       0x6C3483, True,  True ),
    ("🎙️ Journaliste Senior",         0x7D3C98, True,  True ),
    ("📷 Journaliste",                0x8E44AD, True,  True ),
    ("✍️ Rédacteur",                  0xA569BD, True,  True ),

    ("╠══ CITOYENS ══╣",             0x2C2F33, False, False),
    ("🌟 Citoyen VIP",                0xF1C40F, True,  True ),
    ("🏙️ Citoyen",                    0x5D6D7E, True,  True ),
    ("🆕 Nouveau Citoyen",            0x85929E, True,  True ),

    ("╠══ SPECIAL ══╣",              0x2C2F33, False, False),
    ("🤖 Bot",                        0x7289DA, False, False),
    ("🚫 Banni de RP",                0xFF0000, False, False),
]

# ═══════════════════════════════════════════════════════════════
#  DONNÉES — Serveur Illégal RP
# ═══════════════════════════════════════════════════════════════

ILLEGAL_ROLES = [
    ("╔══ DIRECTION ══╗",              0x1C1C1C, False, False),
    ("💀 Parrain",                     0x8B0000, True,  True ),
    ("🩸 Sous-Parrain",                0xA00000, True,  True ),
    ("🔱 Consigliere",                 0xB22222, True,  True ),

    ("╠══ LEADERSHIP ══╣",            0x1C1C1C, False, False),
    ("👁️ Capo",                        0xC0392B, True,  True ),
    ("🗡️ Officier",                    0xE74C3C, True,  True ),
    ("🔫 Soldato",                     0xEC7063, True,  True ),

    ("╠══ MEMBRES ══╣",               0x1C1C1C, False, False),
    ("🥷 Membre Confirmé",             0xFF6B35, True,  True ),
    ("🌑 Membre",                      0xFF8C00, True,  True ),
    ("🔰 Associé",                     0xFFA500, True,  True ),
    ("👁 Prospect",                    0xFFBF00, True,  True ),

    ("╠══ SERVICES ══╣",              0x1C1C1C, False, False),
    ("💊 Chef des Drogues",            0x6C3483, True,  True ),
    ("💰 Chef du Blanchiment",         0x1A5276, True,  True ),
    ("🔧 Chef des Armes",              0x784212, True,  True ),
    ("🚗 Chef des Véhicules",          0x1E8449, True,  True ),
    ("🏠 Chef des Planques",           0x117A65, True,  True ),

    ("╠══ ALLIÉS ══╣",                0x1C1C1C, False, False),
    ("🤝 Organisation Alliée",         0x2E86C1, True,  True ),
    ("🕊️ Trêve",                       0x5D6D7E, True,  True ),

    ("╠══ GANGS ══╣",                 0x1C1C1C, False, False),
    ("🩸 Blood",                       0xCC0000, True,  True ),
    ("💙 Crip",                        0x0000CC, True,  True ),
    ("💛 Ballas",                      0xAA00AA, True,  True ),
    ("🟢 Grove Street",                0x008800, True,  True ),
    ("⬛ Vagos",                       0xFFCC00, True,  True ),
    ("🌊 Marabunta Grande",            0x00AACC, True,  True ),

    ("╠══ CIVILS ══╣",                0x1C1C1C, False, False),
    ("😈 Civil Corrompu",              0x7F8C8D, True,  True ),
    ("👤 Civil",                       0x95A5A6, True,  True ),
    ("🆕 Nouveau",                     0xBDC3C7, True,  True ),

    ("╠══ SPECIAL ══╣",               0x1C1C1C, False, False),
    ("🤖 Bot",                         0x7289DA, False, False),
    ("🚫 Banni",                       0xFF0000, False, False),
    ("🕵️ Infiltré",                    0x2C3E50, False, False),
]

ILLEGAL_STRUCTURE = [
    ("🔞 ══ INFORMATIONS ══", [
        ("📢・annonces",               "text",  "public_ro"),
        ("📜・règlement",              "text",  "public_ro"),
        ("🗺️・présentation",           "text",  "public_ro"),
        ("❓・faq",                    "text",  "public_ro"),
        ("🏆・classement-org",         "text",  "public_ro"),
    ]),
    ("🎭 ══ ACCUEIL ══", [
        ("👋・arrivées-départs",       "text",  "public_ro"),
        ("🪪・présentation",           "text",  "public_rw"),
        ("📩・candidature-org",        "text",  "public_rw"),
        ("💬・discussion-générale",    "text",  "public_rw"),
        ("😂・détente",                "text",  "public_rw"),
        ("🔊・vocal-général",          "voice", "public_rw"),
    ]),
    ("🌆 ══ ROLEPLAY ══", [
        ("📡・radio-criminelle",       "text",  "public_ro"),
        ("🔫・deal-en-cours",          "text",  "public_rw"),
        ("🚗・vente-vehicules",        "text",  "public_rw"),
        ("🏠・vente-planques",         "text",  "public_rw"),
        ("💊・marché-noir",            "text",  "public_rw"),
        ("💰・blanchiment-annonces",   "text",  "public_rw"),
        ("⚔️・guerre-et-trêves",       "text",  "public_ro"),
        ("🔊・vocal-rp",               "voice", "public_rw"),
    ]),
    ("💀 ══ DIRECTION ══", [
        ("📋・réunion-direction",      "text",  "illeg_direction"),
        ("💰・finances-org",           "text",  "illeg_direction"),
        ("🗺️・stratégie",              "text",  "illeg_direction"),
        ("📁・archives-direction",     "text",  "illeg_direction"),
        ("🔊・vocal-direction",        "voice", "illeg_direction"),
    ]),
    ("🗡️ ══ LEADERSHIP ══", [
        ("📋・briefings",              "text",  "illeg_leadership"),
        ("🎯・missions",               "text",  "illeg_leadership"),
        ("👥・recrutement",            "text",  "illeg_leadership"),
        ("📊・rapports",               "text",  "illeg_leadership"),
        ("🔊・vocal-leadership",       "voice", "illeg_leadership"),
    ]),
    ("🥷 ══ MEMBRES ══", [
        ("💬・membres-chat",           "text",  "illeg_membres"),
        ("📋・planning-activités",     "text",  "illeg_membres"),
        ("🎯・contrats-disponibles",   "text",  "illeg_membres"),
        ("📦・stock-ressources",       "text",  "illeg_membres"),
        ("🏠・planques-secrètes",      "text",  "illeg_membres"),
        ("🔊・vocal-membres",          "voice", "illeg_membres"),
        ("🔊・vocal-opération",        "voice", "illeg_membres"),
    ]),
    ("💊 ══ SERVICES ILLÉGAUX ══", [
        ("💊・laboratoire-drogue",     "text",  "illeg_services"),
        ("🔫・arsenal-armes",          "text",  "illeg_services"),
        ("💰・comptabilité-noire",     "text",  "illeg_services"),
        ("🚗・garage-volés",           "text",  "illeg_services"),
        ("🏠・réseau-planques",        "text",  "illeg_services"),
        ("🔊・vocal-services",         "voice", "illeg_services"),
    ]),
    ("🤝 ══ DIPLOMATIE ══", [
        ("🕊️・négociations",           "text",  "illeg_leadership"),
        ("📜・accords-alliances",      "text",  "illeg_leadership"),
        ("⚔️・déclarations-guerre",    "text",  "illeg_leadership"),
        ("🔊・vocal-diplo",            "voice", "illeg_leadership"),
    ]),
    ("🩸 ══ GANGS ══", [
        ("🩸・blood-général",          "text",  "gang_blood"),
        ("🩸・blood-opérations",       "text",  "gang_blood"),
        ("🩸・blood-vocal",            "voice", "gang_blood"),
        ("💙・crip-général",           "text",  "gang_crip"),
        ("💙・crip-opérations",        "text",  "gang_crip"),
        ("💙・crip-vocal",             "voice", "gang_crip"),
        ("💛・ballas-général",         "text",  "gang_ballas"),
        ("💛・ballas-opérations",      "text",  "gang_ballas"),
        ("💛・ballas-vocal",           "voice", "gang_ballas"),
        ("🟢・grove-général",          "text",  "gang_grove"),
        ("🟢・grove-opérations",       "text",  "gang_grove"),
        ("🟢・grove-vocal",            "voice", "gang_grove"),
        ("⬛・vagos-général",          "text",  "gang_vagos"),
        ("⬛・vagos-opérations",       "text",  "gang_vagos"),
        ("⬛・vagos-vocal",            "voice", "gang_vagos"),
        ("🌊・marabunta-général",      "text",  "gang_marabunta"),
        ("🌊・marabunta-opérations",   "text",  "gang_marabunta"),
        ("🌊・marabunta-vocal",        "voice", "gang_marabunta"),
        ("⚔️・inter-gangs",            "text",  "illeg_membres"),
    ]),
    ("🎫 ══ TICKETS ══", [
        ("🎫・ouvrir-un-ticket",       "text",  "public_rw"),
        ("📩・contact-direction",      "text",  "public_rw"),
    ]),
    ("📝 ══ LOGS ══", [
        ("📝・logs-modération",        "text",  "logs"),
        ("👤・logs-membres",           "text",  "logs"),
        ("✏️・logs-messages",          "text",  "logs"),
        ("⚔️・logs-conflits",          "text",  "logs"),
    ]),
]


def _build_illegal_overwrites(g: discord.Guild, perm_key: str, role_map: dict) -> dict:
    """Construit les overwrites pour un salon illégal RP."""
    everyone   = g.default_role
    bot_member = g.me

    def _r(view=None, send=None):
        kw = {}
        if view is not None: kw["view_channel"] = view
        if send is not None: kw["send_messages"] = send
        return discord.PermissionOverwrite(**kw)

    ow = {everyone: _r(view=False, send=False), bot_member: _r(view=True, send=True)}

    direction_keys  = ["💀 parrain", "🩸 sous-parrain", "🔱 consigliere"]
    leadership_keys = direction_keys + ["👁️ capo", "🗡️ officier", "🔫 soldato"]
    membres_keys    = leadership_keys + ["🥷 membre confirmé", "🌑 membre", "🔰 associé", "👁 prospect"]
    services_keys   = membres_keys + ["💊 chef des drogues", "💰 chef du blanchiment",
                                       "🔧 chef des armes", "🚗 chef des véhicules", "🏠 chef des planques"]

    def _apply(keys):
        for k in keys:
            r = role_map.get(k)
            if r: ow[r] = _r(view=True, send=True)

    if perm_key == "public_ro":
        ow[everyone] = _r(view=True, send=False)
        _apply(direction_keys)

    elif perm_key == "public_rw":
        ow[everyone] = _r(view=True, send=True)

    elif perm_key == "illeg_direction":
        _apply(direction_keys)

    elif perm_key == "illeg_leadership":
        _apply(leadership_keys)

    elif perm_key == "illeg_membres":
        _apply(membres_keys)

    elif perm_key == "illeg_services":
        _apply(services_keys)

    elif perm_key == "logs":
        for k in direction_keys:
            r = role_map.get(k)
            if r: ow[r] = _r(view=True, send=False)
        ow[bot_member] = _r(view=True, send=True)

    elif perm_key.startswith("gang_"):
        # Salons privés par gang : direction voit tout, seul le gang concerné y accède
        for k in direction_keys:
            r = role_map.get(k)
            if r: ow[r] = _r(view=True, send=True)
        gang_role_map = {
            "gang_blood":    "🩸 blood",
            "gang_crip":     "💙 crip",
            "gang_ballas":   "💛 ballas",
            "gang_grove":    "🟢 grove street",
            "gang_vagos":    "⬛ vagos",
            "gang_marabunta":"🌊 marabunta grande",
        }
        gang_key = gang_role_map.get(perm_key)
        if gang_key:
            r = role_map.get(gang_key)
            if r: ow[r] = _r(view=True, send=True)

    return ow


@bot.command(name="illegal", aliases=["illegale", "illégal", "illégale", "crime"])
@commands.has_permissions(administrator=True)
@commands.bot_has_permissions(manage_channels=True, manage_roles=True)
async def cmd_illegal(ctx, action: str = "all"):
    """Crée un serveur Organisation Criminelle RP complet.
    +illegal        → rôles + salons
    +illegal roles  → rôles uniquement
    +illegal salons → salons uniquement"""

    g        = ctx.guild
    action   = action.lower()
    do_roles = action in ("all", "roles")
    do_chans = action in ("all", "salons", "channels")

    if not do_roles and not do_chans:
        return await ctx.send(embed=embed_error(
            "Action invalide. Utilise `+illegal`, `+illegal roles` ou `+illegal salons`."
        ))

    msg = await ctx.send(embed=discord.Embed(
        title="🔫  Création du serveur Illégal RP...",
        description="Patiente, cela peut prendre quelques secondes...",
        color=0x8B0000,
        timestamp=datetime.now(timezone.utc)
    ))

    created_roles = skipped_roles = 0
    created_cats  = skipped_cats  = 0
    created_chans = skipped_chans = 0
    errors        = 0

    # ── ÉTAPE 1 : RÔLES ──────────────────────────────────────
    if do_roles:
        existing = {r.name.lower() for r in g.roles}
        for role_name, color, hoist, mentionable in ILLEGAL_ROLES:
            if role_name.lower() in existing:
                skipped_roles += 1
                continue
            try:
                await g.create_role(
                    name=role_name, color=discord.Color(color),
                    hoist=hoist, mentionable=mentionable,
                    reason=f".illegal par {ctx.author}"
                )
                created_roles += 1
                await asyncio.sleep(0.4)
            except Exception:
                errors += 1

        await msg.edit(embed=discord.Embed(
            title="🔫  Illégal RP — Rôles ✅",
            description=(
                f"🏷️ Rôles créés : **{created_roles}** *(ignorés : {skipped_roles})*\n"
                + (f"❌ Erreurs : {errors}\n" if errors else "")
                + ("\n⏳ Création des salons..." if do_chans else "\n✅ Terminé !")
            ),
            color=0x8B0000, timestamp=datetime.now(timezone.utc)
        ))

    # ── ÉTAPE 2 : SALONS ─────────────────────────────────────
    if do_chans:
        role_map   = {r.name.lower(): r for r in g.roles}
        total_cats = len(ILLEGAL_STRUCTURE)
        done_cats  = 0

        for cat_name, channels in ILLEGAL_STRUCTURE:
            done_cats += 1
            await msg.edit(embed=discord.Embed(
                title="🔫  Illégal RP — Salons en cours...",
                description=(
                    f"📁 Catégorie **{done_cats}/{total_cats}** : `{cat_name}`\n"
                    f"💬 Salons créés : **{created_chans}**"
                ),
                color=0x8B0000, timestamp=datetime.now(timezone.utc)
            ))

            cat_perm = channels[0][2] if channels else "illeg_membres"
            cat_ow   = _build_illegal_overwrites(g, cat_perm, role_map)

            cat = discord.utils.get(g.categories, name=cat_name)
            if cat is None:
                try:
                    cat = await g.create_category(cat_name, overwrites=cat_ow, reason=f".illegal par {ctx.author}")
                    created_cats += 1
                    await asyncio.sleep(0.5)
                except Exception:
                    errors += 1
                    continue
            else:
                skipped_cats += 1

            for chan_name, chan_type, perm_key in channels:
                if discord.utils.get(g.channels, name=chan_name, category=cat):
                    skipped_chans += 1
                    continue
                chan_ow = _build_illegal_overwrites(g, perm_key, role_map)
                try:
                    if chan_type == "voice":
                        await g.create_voice_channel(chan_name, category=cat, overwrites=chan_ow, reason=f".illegal par {ctx.author}")
                    else:
                        await g.create_text_channel(chan_name, category=cat, overwrites=chan_ow, reason=f".illegal par {ctx.author}")
                    created_chans += 1
                    await asyncio.sleep(0.4)
                except Exception:
                    errors += 1

    # ── RÉSUMÉ ───────────────────────────────────────────────
    desc = ""
    if do_roles:
        desc += f"🏷️ **Rôles créés :** {created_roles} *(ignorés : {skipped_roles})*\n"
    if do_chans:
        desc += (
            f"📁 **Catégories créées :** {created_cats} *(ignorées : {skipped_cats})*\n"
            f"💬 **Salons créés :** {created_chans} *(ignorés : {skipped_chans})*\n"
        )
    if errors:
        desc += f"❌ **Erreurs :** {errors}\n"
    desc += (
        "\n💀 **Serveur Illégal RP prêt !**\n\n"
        "**Étapes suivantes :**\n"
        "• `.welcome set #👋・arrivées-départs` — bienvenue\n"
        "• `.setlogs #📝・logs-modération` — logs\n"
        "• `.sethierarchie #🏆・classement-org` — hiérarchie live\n"
        "• `.setup_panel #🎫・ouvrir-un-ticket` — tickets"
    )

    await msg.edit(embed=discord.Embed(
        title="✅  Serveur Illégal RP créé !",
        description=desc,
        color=0xFF4444,
        timestamp=datetime.now(timezone.utc)
    ))

    log_e = discord.Embed(title="🔫 [BOT] +illegal exécuté", color=0x8B0000, timestamp=datetime.now(timezone.utc))
    log_e.add_field(name="🛡️ Staff",        value=format_staff(ctx.author), inline=True)
    log_e.add_field(name="🏷️ Rôles créés",  value=str(created_roles),       inline=True)
    log_e.add_field(name="💬 Salons créés", value=str(created_chans),        inline=True)
    log_e.set_footer(text=f"Serveur : {g.name}")
    await send_log(g, log_e)


@cmd_illegal.error
async def cmd_illegal_error(ctx, error):
    if isinstance(error, commands.MissingPermissions):
        await ctx.send(embed=embed_error("Tu as besoin de la permission **Administrateur** pour utiliser `.illegal`."))
    elif isinstance(error, commands.BotMissingPermissions):
        await ctx.send(embed=embed_error("J'ai besoin des permissions **Gérer les salons** et **Gérer les rôles**."))


# Format chan : (nom, type, perm_key)
# perm_key définit qui peut lire/écrire (résolu dynamiquement après création des rôles)
#   "public_ro"   → tout le monde lit, personne n'écrit (annonces, règlement...)
#   "public_rw"   → tout le monde lit et écrit (discussion, détente...)
#   "public_media"→ tout le monde lit, seuls les médias écrivent
#   "gov"         → gouvernement + direction uniquement
#   "justice"     → justice + direction
#   "lspd"        → LSPD + direction
#   "ems"         → EMS + direction
#   "media"       → médias + direction
#   "staff"       → tous les rôles staff
#   "logs"        → bot + direction uniquement (lecture seule pour staff)

LEGAL_STRUCTURE = [
    ("🏛️ ══ INFORMATIONS ══", [
        ("📢・annonces",               "text",  "public_ro"),
        ("📜・règlement",              "text",  "public_ro"),
        ("🗺️・présentation-serveur",   "text",  "public_ro"),
        ("❓・faq",                    "text",  "public_ro"),
        ("📰・journal-officiel",       "text",  "public_ro"),
        ("📊・vote-citoyen",           "text",  "public_ro"),
        ("🏆・tableau-des-grades",     "text",  "public_ro"),
    ]),
    ("🎭 ══ BIENVENUE ══", [
        ("👋・arrivées-départs",       "text",  "public_ro"),
        ("🪪・présentation",           "text",  "public_rw"),
        ("🎫・demande-grade",          "text",  "public_rw"),
        ("📩・candidatures",           "text",  "public_rw"),
    ]),
    ("💬 ══ GÉNÉRAL ══", [
        ("💬・discussion-générale",    "text",  "public_rw"),
        ("😂・détente",                "text",  "public_rw"),
        ("🖼️・galerie-photos",         "text",  "public_rw"),
        ("🎮・hors-rp",                "text",  "public_rw"),
        ("🎁・giveaways",              "text",  "public_ro"),
        ("🔊・vocal-général",          "voice", "public_rw"),
        ("🎵・vocal-musique",          "voice", "public_rw"),
    ]),
    ("🏙️ ══ ROLEPLAY ══", [
        ("📡・radio-publique",         "text",  "public_ro"),
        ("📰・presse-officielle",      "text",  "public_media"),
        ("🚨・avis-de-recherche",      "text",  "public_ro"),
        ("💼・offres-emploi",          "text",  "public_rw"),
        ("🏠・annonces-immobilier",    "text",  "public_rw"),
        ("🚗・marché-vehicules",       "text",  "public_rw"),
        ("⚖️・tribunal-public",        "text",  "public_ro"),
        ("🔊・vocal-rp",               "voice", "public_rw"),
    ]),
    ("🏛️ ══ GOUVERNEMENT ══", [
        ("📋・conseil-des-ministres",  "text",  "gov"),
        ("🗳️・votes-gouvernement",     "text",  "gov"),
        ("📜・projets-de-loi",         "text",  "gov"),
        ("📁・archives-légales",       "text",  "gov"),
        ("📣・annonces-officielles",   "text",  "gov"),
        ("🔊・réunion-gouvernement",   "voice", "gov"),
    ]),
    ("⚖️ ══ JUSTICE ══", [
        ("📋・dossiers-judiciaires",   "text",  "justice"),
        ("🔨・jugements",              "text",  "justice"),
        ("📜・jurisprudence",          "text",  "justice"),
        ("📩・demande-avocat",         "text",  "justice"),
        ("📁・archives-tribunal",      "text",  "justice"),
        ("🔊・salle-audience",         "voice", "justice"),
        ("🔊・délibérations",          "voice", "justice"),
    ]),
    ("👮 ══ LSPD ══", [
        ("📋・briefings-lspd",         "text",  "lspd"),
        ("🚨・rapports-incidents",     "text",  "lspd"),
        ("🔎・avis-recherche-interne", "text",  "lspd"),
        ("📁・dossiers-suspects",      "text",  "lspd"),
        ("🚔・patrouilles",            "text",  "lspd"),
        ("📩・recrutement-lspd",       "text",  "lspd"),
        ("🔊・dispatch",               "voice", "lspd"),
        ("🔊・vocal-patrouille",       "voice", "lspd"),
        ("🔊・vocal-commandement",     "voice", "lspd"),
    ]),
    ("🏥 ══ EMS / MÉDICAL ══", [
        ("📋・protocoles-médicaux",    "text",  "ems"),
        ("🚑・interventions",          "text",  "ems"),
        ("💊・stock-médical",          "text",  "ems"),
        ("📩・recrutement-ems",        "text",  "ems"),
        ("🔊・dispatch-médical",       "voice", "ems"),
        ("🔊・vocal-hôpital",          "voice", "ems"),
    ]),
    ("📰 ══ MÉDIAS ══", [
        ("📡・rédaction",              "text",  "media"),
        ("🎙️・interviews",             "text",  "media"),
        ("📷・reportages",             "text",  "media"),
        ("🔊・studio-radio",           "voice", "media"),
    ]),
    ("🎫 ══ TICKETS ══", [
        ("🎫・ouvrir-un-ticket",       "text",  "staff"),
        ("📩・demandes-citoyennes",    "text",  "staff"),
    ]),
    ("📝 ══ LOGS ══", [
        ("📝・logs-modération",        "text",  "logs"),
        ("👤・logs-membres",           "text",  "logs"),
        ("✏️・logs-messages",          "text",  "logs"),
        ("🔑・logs-rôles",             "text",  "logs"),
        ("🚨・logs-alertes",           "text",  "logs"),
    ]),
]


def _build_legal_overwrites(g: discord.Guild, perm_key: str, role_map: dict) -> dict:
    """
    Construit les overwrites Discord selon la clé de permission.
    role_map : nom_clé → discord.Role (peuplé après création des rôles)
    """
    everyone   = g.default_role
    bot_member = g.me

    # Rôles de direction (peuvent tout voir)
    direction = [r for k in ["président", "premier ministre", "ministre", "fondateur", "admin"]
                 for r in [role_map.get(k)] if r]
    # Tous les rôles staff métier
    all_staff = [r for k in ["juge", "commissaire", "directeur médical", "directeur des médias",
                              "sénateur", "procureur", "avocat", "modérat", "manager"]
                 for r in [role_map.get(k)] if r]

    def _r(view=None, send=None, connect=None):
        kw = {}
        if view    is not None: kw["view_channel"]  = view
        if send    is not None: kw["send_messages"]  = send
        if connect is not None: kw["connect"]        = connect
        return discord.PermissionOverwrite(**kw)

    ow = {everyone: _r(view=False, send=False), bot_member: _r(view=True, send=True)}

    if perm_key == "public_ro":
        ow[everyone] = _r(view=True, send=False)
        for r in direction: ow[r] = _r(view=True, send=True)

    elif perm_key == "public_rw":
        ow[everyone] = _r(view=True, send=True)

    elif perm_key == "public_media":
        ow[everyone] = _r(view=True, send=False)
        for key in ["directeur des médias", "journaliste senior", "journaliste", "rédacteur"]:
            r = role_map.get(key)
            if r: ow[r] = _r(view=True, send=True)
        for r in direction: ow[r] = _r(view=True, send=True)

    elif perm_key == "gov":
        keys = ["président de la république", "premier ministre",
                "ministre de la justice", "ministre de l'intérieur",
                "ministre de la santé", "ministre des médias",
                "sénateur", "député", "secrétaire d'état"]
        for key in keys:
            r = role_map.get(key)
            if r: ow[r] = _r(view=True, send=True)

    elif perm_key == "justice":
        keys = ["juge en chef", "juge", "procureur", "avocat", "greffier",
                "président de la république", "ministre de la justice"]
        for key in keys:
            r = role_map.get(key)
            if r: ow[r] = _r(view=True, send=True)

    elif perm_key == "lspd":
        keys = ["commissaire", "commandant lspd", "lieutenant", "sergent",
                "officier", "stagiaire lspd",
                "président de la république", "ministre de l'intérieur"]
        for key in keys:
            r = role_map.get(key)
            if r: ow[r] = _r(view=True, send=True)

    elif perm_key == "ems":
        keys = ["directeur médical", "médecin chef", "médecin", "infirmier", "stagiaire ems",
                "président de la république", "ministre de la santé"]
        for key in keys:
            r = role_map.get(key)
            if r: ow[r] = _r(view=True, send=True)

    elif perm_key == "media":
        keys = ["directeur des médias", "journaliste senior", "journaliste", "rédacteur",
                "président de la république", "ministre des médias"]
        for key in keys:
            r = role_map.get(key)
            if r: ow[r] = _r(view=True, send=True)

    elif perm_key == "staff":
        # Tous les rôles avec hoist = True (staff visible dans la liste membres)
        ow[everyone] = _r(view=True, send=True)   # ticket ouvert par tout le monde
        for r in g.roles:
            if r.hoist and not r.is_default():
                ow[r] = _r(view=True, send=True)

    elif perm_key == "logs":
        # Lecture seule pour direction, écriture uniquement pour le bot
        for r in direction:
            if r: ow[r] = _r(view=True, send=False)
        ow[bot_member] = _r(view=True, send=True)

    return ow


@bot.command(name="legal")
@commands.has_permissions(administrator=True)
@commands.bot_has_permissions(manage_channels=True, manage_roles=True)
async def cmd_legal(ctx, action: str = "all"):
    """Crée un serveur légal RP complet avec permissions précises par rôle.
    +legal        → rôles + salons
    +legal roles  → rôles uniquement
    +legal salons → salons uniquement"""

    g        = ctx.guild
    action   = action.lower()
    do_roles = action in ("all", "roles")
    do_chans = action in ("all", "salons", "channels")

    if not do_roles and not do_chans:
        return await ctx.send(embed=embed_error(
            "Action invalide. Utilise `+legal`, `+legal roles` ou `+legal salons`."
        ))

    msg = await ctx.send(embed=discord.Embed(
        title="⚖️  Création du serveur Légal RP...",
        description="Patiente, cela peut prendre quelques secondes...",
        color=0x8E44AD,
        timestamp=datetime.now(timezone.utc)
    ))

    created_roles = skipped_roles = 0
    created_cats  = skipped_cats  = 0
    created_chans = skipped_chans = 0
    errors        = 0

    # ── ÉTAPE 1 : RÔLES ──────────────────────────────────────
    if do_roles:
        existing_role_names = {r.name.lower() for r in g.roles}
        for role_name, color, hoist, mentionable in LEGAL_ROLES:
            if role_name.lower() in existing_role_names:
                skipped_roles += 1
                continue
            try:
                await g.create_role(
                    name=role_name, color=discord.Color(color),
                    hoist=hoist, mentionable=mentionable,
                    reason=f".legal par {ctx.author}"
                )
                created_roles += 1
                await asyncio.sleep(0.4)
            except Exception:
                errors += 1

        await msg.edit(embed=discord.Embed(
            title="⚖️  Légal RP — Rôles ✅",
            description=(
                f"🏷️ Rôles créés : **{created_roles}** *(ignorés : {skipped_roles})*\n"
                + (f"❌ Erreurs : {errors}\n" if errors else "")
                + ("\n⏳ Création des salons..." if do_chans else "\n✅ Terminé !")
            ),
            color=0x8E44AD, timestamp=datetime.now(timezone.utc)
        ))

    # ── ÉTAPE 2 : SALONS avec permissions précises ────────────
    if do_chans:
        # Construire un dictionnaire nom_rôle_lower → discord.Role
        role_map = {r.name.lower(): r for r in g.roles}

        total_cats  = len(LEGAL_STRUCTURE)
        done_cats   = 0

        for cat_name, channels in LEGAL_STRUCTURE:
            done_cats += 1
            await msg.edit(embed=discord.Embed(
                title="⚖️  Légal RP — Salons en cours...",
                description=(
                    f"📁 Catégorie **{done_cats}/{total_cats}** : `{cat_name}`\n"
                    f"💬 Salons créés : **{created_chans}**"
                ),
                color=0x8E44AD, timestamp=datetime.now(timezone.utc)
            ))

            # Trouver un perm_key représentatif pour la catégorie (premier salon)
            cat_perm_key = channels[0][2] if channels else "staff"
            cat_ow       = _build_legal_overwrites(g, cat_perm_key, role_map)

            cat = discord.utils.get(g.categories, name=cat_name)
            if cat is None:
                try:
                    cat = await g.create_category(cat_name, overwrites=cat_ow, reason=f".legal par {ctx.author}")
                    created_cats += 1
                    await asyncio.sleep(0.5)
                except Exception:
                    errors += 1
                    continue
            else:
                skipped_cats += 1

            for chan_name, chan_type, perm_key in channels:
                existing = discord.utils.get(g.channels, name=chan_name, category=cat)
                if existing:
                    skipped_chans += 1
                    continue
                chan_ow = _build_legal_overwrites(g, perm_key, role_map)
                try:
                    if chan_type == "voice":
                        await g.create_voice_channel(chan_name, category=cat, overwrites=chan_ow, reason=f".legal par {ctx.author}")
                    else:
                        await g.create_text_channel(chan_name, category=cat, overwrites=chan_ow, reason=f".legal par {ctx.author}")
                    created_chans += 1
                    await asyncio.sleep(0.4)
                except Exception:
                    errors += 1

    # ── RÉSUMÉ ───────────────────────────────────────────────
    desc = ""
    if do_roles:
        desc += f"🏷️ **Rôles créés :** {created_roles} *(ignorés : {skipped_roles})*\n"
    if do_chans:
        desc += (
            f"📁 **Catégories créées :** {created_cats} *(ignorées : {skipped_cats})*\n"
            f"💬 **Salons créés :** {created_chans} *(ignorés : {skipped_chans})*\n"
        )
    if errors:
        desc += f"❌ **Erreurs :** {errors}\n"
    desc += (
        "\n✅ **Serveur Légal RP prêt !**\n\n"
        "**Étapes suivantes :**\n"
        "• `.welcome set #👋・arrivées-départs` — bienvenue\n"
        "• `.setlogs #📝・logs-modération` — logs\n"
        "• `.sethierarchie #🏆・tableau-des-grades` — hiérarchie live\n"
        "• `.setup_panel #🎫・ouvrir-un-ticket` — tickets"
    )

    await msg.edit(embed=discord.Embed(
        title="✅  Serveur Légal RP créé !",
        description=desc,
        color=0x00FF88,
        timestamp=datetime.now(timezone.utc)
    ))

    log_e = discord.Embed(title="⚖️ [BOT] +legal exécuté", color=0x8E44AD, timestamp=datetime.now(timezone.utc))
    log_e.add_field(name="🛡️ Staff",        value=format_staff(ctx.author), inline=True)
    log_e.add_field(name="🏷️ Rôles créés",  value=str(created_roles),       inline=True)
    log_e.add_field(name="💬 Salons créés", value=str(created_chans),        inline=True)
    log_e.set_footer(text=f"Serveur : {g.name}")
    await send_log(g, log_e)


@cmd_legal.error
async def cmd_legal_error(ctx, error):
    if isinstance(error, commands.MissingPermissions):
        await ctx.send(embed=embed_error("Tu as besoin de la permission **Administrateur** pour utiliser `.legal`."))
    elif isinstance(error, commands.BotMissingPermissions):
        await ctx.send(embed=embed_error("J'ai besoin des permissions **Gérer les salons** et **Gérer les rôles**."))

# ═══════════════════════════════════════════════════════════════
# Stockage : guild_id → [liste d'événements]
events_data: dict[int, list] = {}
# Salon d'annonce des événements par guild : guild_id → channel_id
events_channel_config: dict[int, int] = {}

def _next_event_id(guild_id: int) -> int:
    evts = events_data.get(guild_id, [])
    if not evts:
        return 1
    return max(e["id"] for e in evts) + 1

@bot.command(name="seteventchannel", aliases=["evenementchannel"])
@commands.has_permissions(manage_guild=True)
async def cmd_seteventchannel(ctx, channel: discord.TextChannel = None):
    """
    Définit le salon où les événements seront annoncés.
    +seteventchannel #salon
    """
    ch = channel or ctx.channel
    events_channel_config[ctx.guild.id] = ch.id
    await ctx.send(embed=embed_success(
        f"Salon d'événements défini sur {ch.mention}\n"
        "Les prochains événements créés y seront annoncés automatiquement."
    ))

@bot.command(name="evenement", aliases=["event", "newevent"])
@commands.has_permissions(manage_events=True)
async def cmd_evenement(ctx, *, args: str = ""):
    """
    Crée un événement et l'annonce dans le salon configuré.

    Format :
      +evenement <titre> | <description> | <date/heure> [| <lieu>]

    Exemples :
      +evenement Tournoi du vendredi | Tournoi 1v1 ouvert à tous | Vendredi 20h
      +evenement Soirée RP | Événement spécial en ville | 10/05 à 21h | Mairie
    """
    if not args.strip():
        return await ctx.send(embed=discord.Embed(
            title="📅  Créer un événement",
            description=(
                "**Usage :**\n"
                "`.evenement <titre> | <description> | <date/heure> [| <lieu>]`\n\n"
                "**Exemples :**\n"
                "`.evenement Tournoi | 1v1 ouvert à tous | Vendredi 20h`\n"
                "`.evenement Soirée RP | Event en ville | 10/05 à 21h | Mairie`\n\n"
                "**Autres commandes :**\n"
                "`.events` — Liste des événements actifs\n"
                "`.delevent <id>` — Supprimer un événement\n"
                "`.seteventchannel #salon` — Définir le salon d'annonce"
            ),
            color=0x5865F2
        ))

    parts = [p.strip() for p in args.split("|")]
    if len(parts) < 3:
        return await ctx.send(embed=embed_error(
            "Format invalide. Utilise : `.evenement <titre> | <description> | <date/heure> [| <lieu>]`"
        ))

    titre       = parts[0][:100]
    description = parts[1][:1024]
    date_heure  = parts[2][:100]
    lieu        = parts[3][:100] if len(parts) >= 4 else "Non précisé"

    evt_id = _next_event_id(ctx.guild.id)
    entry = {
        "id":          evt_id,
        "titre":       titre,
        "description": description,
        "date":        date_heure,
        "lieu":        lieu,
        "organisateur": str(ctx.author),
        "organisateur_id": ctx.author.id,
        "cree_le":     datetime.now(timezone.utc).strftime("%d/%m/%Y à %H:%M"),
        "participants": [],
    }
    events_data.setdefault(ctx.guild.id, []).append(entry)

    # ── Embed d'annonce ──────────────────────────────────────
    e = discord.Embed(
        title=f"🎉  {titre}",
        description=description,
        color=0x5865F2,
        timestamp=datetime.now(timezone.utc)
    )
    e.add_field(name="📅 Date / Heure",   value=date_heure,         inline=True)
    e.add_field(name="📍 Lieu",           value=lieu,               inline=True)
    e.add_field(name="👤 Organisateur",   value=ctx.author.mention, inline=True)
    e.add_field(name="🆔 ID événement",   value=f"`#{evt_id}`",     inline=True)
    e.set_footer(text=f"Événement créé sur {ctx.guild.name} • +joinevt {evt_id} pour participer")
    if ctx.guild.icon:
        e.set_thumbnail(url=ctx.guild.icon.url)

    # Confirmation dans le salon courant
    await ctx.send(embed=discord.Embed(
        title="✅  Événement créé !",
        description=f"**{titre}** (ID `#{evt_id}`) a été créé avec succès.",
        color=0x00FF88
    ))

    # Annonce dans le salon événement si configuré
    evt_ch_id = events_channel_config.get(ctx.guild.id)
    if evt_ch_id:
        evt_ch = ctx.guild.get_channel(evt_ch_id)
        if evt_ch:
            view = EventJoinView(evt_id)
            msg = await evt_ch.send(
                content="@here 🎉 **Nouvel événement !**",
                embed=e,
                view=view
            )
            entry["message_id"] = msg.id
            entry["channel_id"] = evt_ch_id
    else:
        # Pas de salon configuré : annonce dans le salon courant
        view = EventJoinView(evt_id)
        msg = await ctx.send(embed=e, view=view)
        entry["message_id"] = msg.id
        entry["channel_id"] = ctx.channel.id

    # Log
    log_e = discord.Embed(title="🎉 [BOT] Événement créé", color=0x5865F2, timestamp=datetime.now(timezone.utc))
    log_e.add_field(name="📌 Titre",        value=titre,              inline=True)
    log_e.add_field(name="🆔 ID",           value=f"#{evt_id}",       inline=True)
    log_e.add_field(name="📅 Date",         value=date_heure,         inline=True)
    log_e.add_field(name="👤 Organisateur", value=ctx.author.mention, inline=True)
    log_e.set_footer(text=f"Salon : #{ctx.channel.name} • Par {ctx.author.display_name} ({ctx.author})")
    await send_log(ctx.guild, log_e)


class EventJoinView(discord.ui.View):
    """Bouton pour rejoindre/quitter un événement."""
    def __init__(self, evt_id: int):
        super().__init__(timeout=None)
        self.evt_id = evt_id

    @discord.ui.button(label="✅ Participer", style=discord.ButtonStyle.success, custom_id="evt_join")
    async def btn_join(self, interaction: discord.Interaction, button: discord.ui.Button):
        guild_evts = events_data.get(interaction.guild_id, [])
        evt = next((e for e in guild_evts if e["id"] == self.evt_id), None)
        if not evt:
            return await interaction.response.send_message("❌ Événement introuvable.", ephemeral=True)
        uid = interaction.user.id
        if uid in evt["participants"]:
            return await interaction.response.send_message(
                "✅ Tu es déjà inscrit à cet événement !", ephemeral=True
            )
        evt["participants"].append(uid)
        await interaction.response.send_message(
            f"🎉 Tu es maintenant inscrit à **{evt['titre']}** ! ({len(evt['participants'])} participant(s))",
            ephemeral=True
        )
        # Mettre à jour l'embed pour afficher le nb de participants
        await _refresh_event_embed(interaction.guild, evt)

    @discord.ui.button(label="❌ Se désinscrire", style=discord.ButtonStyle.danger, custom_id="evt_leave")
    async def btn_leave(self, interaction: discord.Interaction, button: discord.ui.Button):
        guild_evts = events_data.get(interaction.guild_id, [])
        evt = next((e for e in guild_evts if e["id"] == self.evt_id), None)
        if not evt:
            return await interaction.response.send_message("❌ Événement introuvable.", ephemeral=True)
        uid = interaction.user.id
        if uid not in evt["participants"]:
            return await interaction.response.send_message("Tu n'es pas inscrit à cet événement.", ephemeral=True)
        evt["participants"].remove(uid)
        await interaction.response.send_message(
            f"Tu t'es désinscrit de **{evt['titre']}**.",
            ephemeral=True
        )
        await _refresh_event_embed(interaction.guild, evt)

    @discord.ui.button(label="👥 Participants", style=discord.ButtonStyle.secondary, custom_id="evt_list")
    async def btn_list(self, interaction: discord.Interaction, button: discord.ui.Button):
        guild_evts = events_data.get(interaction.guild_id, [])
        evt = next((e for e in guild_evts if e["id"] == self.evt_id), None)
        if not evt:
            return await interaction.response.send_message("❌ Événement introuvable.", ephemeral=True)
        if not evt["participants"]:
            return await interaction.response.send_message("Aucun participant pour l'instant.", ephemeral=True)
        lines = []
        for uid in evt["participants"][:30]:
            m = interaction.guild.get_member(uid)
            lines.append(m.mention if m else f"`ID {uid}`")
        txt = "\n".join(lines)
        if len(evt["participants"]) > 30:
            txt += f"\n… et {len(evt['participants']) - 30} autres"
        await interaction.response.send_message(
            f"**👥 Participants de {evt['titre']} ({len(evt['participants'])}) :**\n{txt}",
            ephemeral=True
        )


async def _refresh_event_embed(guild: discord.Guild, evt: dict):
    """Met à jour l'embed de l'événement avec le nombre de participants."""
    ch_id  = evt.get("channel_id")
    msg_id = evt.get("message_id")
    if not ch_id or not msg_id:
        return
    ch = guild.get_channel(ch_id)
    if not ch:
        return
    try:
        msg = await ch.fetch_message(msg_id)
        if not msg.embeds:
            return
        emb = msg.embeds[0].copy()
        # Mettre à jour ou ajouter le champ participants
        fields = [f for f in emb.fields if f.name != "👥 Participants"]
        emb.clear_fields()
        for f in fields:
            emb.add_field(name=f.name, value=f.value, inline=f.inline)
        emb.add_field(name="👥 Participants", value=str(len(evt["participants"])), inline=True)
        await msg.edit(embed=emb)
    except Exception:
        pass


@bot.command(name="events", aliases=["evenements", "listevents"])
async def cmd_events(ctx):
    """Affiche la liste des événements actifs du serveur."""
    guild_evts = events_data.get(ctx.guild.id, [])
    if not guild_evts:
        return await ctx.send(embed=embed_error("Aucun événement actif sur ce serveur."))
    e = discord.Embed(
        title=f"📅  Événements du serveur ({len(guild_evts)})",
        color=0x5865F2,
        timestamp=datetime.now(timezone.utc)
    )
    for evt in guild_evts[-10:]:
        e.add_field(
            name=f"#{evt['id']} — {evt['titre']}",
            value=(
                f"📅 {evt['date']}\n"
                f"📍 {evt['lieu']}\n"
                f"👥 {len(evt['participants'])} participant(s)\n"
                f"👤 {evt['organisateur']}"
            ),
            inline=False
        )
    e.set_footer(text=".delevent <id> pour supprimer • +evenement pour créer")
    await ctx.send(embed=e)


@bot.command(name="delevent", aliases=["deletevent", "suppevent"])
@commands.has_permissions(manage_events=True)
async def cmd_delevent(ctx, evt_id: int):
    """Supprime un événement par son ID. +delevent <id>"""
    guild_evts = events_data.get(ctx.guild.id, [])
    evt = next((e for e in guild_evts if e["id"] == evt_id), None)
    if not evt:
        return await ctx.send(embed=embed_error(f"Événement `#{evt_id}` introuvable."))
    guild_evts.remove(evt)

    # Supprimer le message si possible
    ch_id  = evt.get("channel_id")
    msg_id = evt.get("message_id")
    if ch_id and msg_id:
        ch = ctx.guild.get_channel(ch_id)
        if ch:
            try:
                msg = await ch.fetch_message(msg_id)
                await msg.delete()
            except Exception:
                pass

    await ctx.send(embed=embed_success(f"Événement **{evt['titre']}** (`#{evt_id}`) supprimé."))
    log_e = discord.Embed(title="🗑️ [BOT] Événement supprimé", color=0xFF6B35, timestamp=datetime.now(timezone.utc))
    log_e.add_field(name="📌 Titre",   value=evt['titre'],        inline=True)
    log_e.add_field(name="🆔 ID",      value=f"#{evt_id}",        inline=True)
    log_e.add_field(name="🛡️ Staff",   value=format_staff(ctx.author),  inline=True)
    await send_log(ctx.guild, log_e)


@bot.command(name="eventinfo", aliases=["infoevt"])
async def cmd_eventinfo(ctx, evt_id: int):
    """Affiche les détails d'un événement. +eventinfo <id>"""
    guild_evts = events_data.get(ctx.guild.id, [])
    evt = next((e for e in guild_evts if e["id"] == evt_id), None)
    if not evt:
        return await ctx.send(embed=embed_error(f"Événement `#{evt_id}` introuvable."))

    participants_txt = "Aucun"
    if evt["participants"]:
        lines = []
        for uid in evt["participants"][:20]:
            m = ctx.guild.get_member(uid)
            lines.append(m.mention if m else f"`{uid}`")
        participants_txt = " ".join(lines)
        if len(evt["participants"]) > 20:
            participants_txt += f" … +{len(evt['participants'])-20}"

    e = discord.Embed(
        title=f"🎉  {evt['titre']} (#{evt_id})",
        description=evt["description"],
        color=0x5865F2,
        timestamp=datetime.now(timezone.utc)
    )
    e.add_field(name="📅 Date / Heure",   value=evt["date"],          inline=True)
    e.add_field(name="📍 Lieu",           value=evt["lieu"],          inline=True)
    e.add_field(name="👤 Organisateur",   value=evt["organisateur"],  inline=True)
    e.add_field(name="📆 Créé le",        value=evt["cree_le"],       inline=True)
    e.add_field(name=f"👥 Participants ({len(evt['participants'])})", value=participants_txt, inline=False)
    e.set_footer(text=f"Serveur : {ctx.guild.name}")
    await ctx.send(embed=e)





# ═══════════════════════════════════════════════════════════════
#  +servers — Liste des serveurs du bot (owner only)
# ═══════════════════════════════════════════════════════════════

@bot.command(name="servers", aliases=["guilds", "serveurs"])
async def cmd_servers(ctx):
    """Affiche tous les serveurs où le bot est présent avec lien invite + bouton quitter. (Owner uniquement)"""
    if ctx.author.id != OWNER_ID:
        return await ctx.send(embed=embed_error("Commande réservée au propriétaire du bot."))

    guilds = sorted(bot.guilds, key=lambda g: g.member_count, reverse=True)
    total_membres = sum(g.member_count for g in guilds)
    owner = ctx.author

    # Envoie une carte par serveur (max 25 par message groupé)
    pages = [guilds[i:i+5] for i in range(0, len(guilds), 5)]
    page_idx = [0]

    async def make_page(p_idx):
        embeds = []
        views  = []
        for g in pages[p_idx]:
            # Créer un lien d'invitation via le premier salon textuel accessible
            invite_url = None
            for ch in g.text_channels:
                try:
                    inv = await ch.create_invite(max_age=0, max_uses=0, unique=False, reason="[BOT] Invite demandée par owner")
                    invite_url = inv.url
                    break
                except Exception:
                    continue

            g_owner = g.owner
            owner_str = str(g_owner) if g_owner else "Inconnu"

            e = discord.Embed(
                title="🏠 " + g.name,
                color=0x5865F2,
                timestamp=datetime.now(timezone.utc)
            )
            if g.icon:
                e.set_thumbnail(url=g.icon.url)
            e.add_field(name="👥 Membres",    value=str(g.member_count), inline=True)
            e.add_field(name="👑 Propriétaire", value=owner_str,          inline=True)
            e.add_field(name="🆔 ID",          value="`" + str(g.id) + "`", inline=True)
            e.add_field(
                name="🔗 Invitation",
                value="[Cliquer ici](" + invite_url + ")" if invite_url else "❌ Impossible de créer un lien",
                inline=False
            )
            e.set_footer(text="Page " + str(p_idx + 1) + "/" + str(len(pages)))
            embeds.append(e)

            # View avec bouton invite + bouton quitter
            view = discord.ui.View(timeout=120)
            if invite_url:
                view.add_item(discord.ui.Button(
                    label="Rejoindre",
                    url=invite_url,
                    style=discord.ButtonStyle.link,
                    emoji="🔗"
                ))

            # Bouton pour retirer le bot du serveur
            leave_btn = discord.ui.Button(
                label="Retirer le bot",
                style=discord.ButtonStyle.danger,
                emoji="❌",
                custom_id="leave_" + str(g.id)
            )
            guild_id = g.id

            async def leave_callback(interaction: discord.Interaction, gid=guild_id):
                if interaction.user.id != OWNER_ID:
                    return await interaction.response.send_message("❌ Réservé au propriétaire.", ephemeral=True)
                target_guild = bot.get_guild(gid)
                if target_guild:
                    await interaction.response.send_message(
                        "✅ Le bot a quitté **" + target_guild.name + "**.", ephemeral=True
                    )
                    await target_guild.leave()
                else:
                    await interaction.response.send_message("❌ Serveur introuvable.", ephemeral=True)

            leave_btn.callback = leave_callback
            view.add_item(leave_btn)
            views.append(view)

        return embeds, views

    # Envoi de la première page
    embeds, views = await make_page(0)
    # Message d'en-tête
    header = discord.Embed(
        title="🌐 Serveurs du bot",
        description=(
            "**" + str(len(guilds)) + "** serveur(s) • "
            "**" + f"{total_membres:,}" + "** membres au total\n\n"
            "Utilise ⬅️ ➡️ pour naviguer entre les pages."
        ),
        color=0x5865F2
    )
    await ctx.send(embed=header)
    messages = []
    for e, v in zip(embeds, views):
        m = await ctx.send(embed=e, view=v)
        messages.append(m)

    if len(pages) == 1:
        return

    # Navigation par réactions sur le message d'en-tête
    nav_msg = await ctx.send("⬅️  **Page 1/" + str(len(pages)) + "**  ➡️")
    await nav_msg.add_reaction("⬅️")
    await nav_msg.add_reaction("➡️")

    def check(reaction, user):
        return (
            user == ctx.author
            and str(reaction.emoji) in ["⬅️", "➡️"]
            and reaction.message.id == nav_msg.id
        )

    while True:
        try:
            reaction, user = await bot.wait_for("reaction_add", timeout=120.0, check=check)
            if str(reaction.emoji) == "➡️":
                page_idx[0] = min(page_idx[0] + 1, len(pages) - 1)
            else:
                page_idx[0] = max(page_idx[0] - 1, 0)

            new_embeds, new_views = await make_page(page_idx[0])
            # Supprimer les anciens messages
            for m in messages:
                try:
                    await m.delete()
                except Exception:
                    pass
            messages.clear()
            for e, v in zip(new_embeds, new_views):
                m = await ctx.send(embed=e, view=v)
                messages.append(m)
            await nav_msg.edit(content="⬅️  **Page " + str(page_idx[0]+1) + "/" + str(len(pages)) + "**  ➡️")
            try:
                await nav_msg.remove_reaction(reaction, user)
            except Exception:
                pass
        except asyncio.TimeoutError:
            break


# ═══════════════════════════════════════════════════════════════
#  SYSTÈME ANTILINK
# ═══════════════════════════════════════════════════════════════

antilink_config: dict[int, dict] = {}

_URL_RE = re.compile(
    r"(https?://|discord\.gg/|discord\.com/invite/|www\.)",
    re.IGNORECASE
)

@bot.event
async def on_message(message: discord.Message):
    if message.author.bot or not message.guild:
        await bot.process_commands(message)
        return

    cfg = antilink_config.get(message.guild.id)
    if cfg and cfg.get("enabled"):
        if message.channel.id not in cfg.get("whitelist_channels", []):
            member = message.author
            has_perm = (
                member.guild_permissions.manage_messages
                or any(r.id in cfg.get("whitelist_roles", []) for r in member.roles)
            )
            if not has_perm and _URL_RE.search(message.content):
                try:
                    await message.delete()
                except Exception:
                    pass

                action = cfg.get("action", "delete")
                warn_e = discord.Embed(
                    title="🔗 Lien non autorisé",
                    description=member.mention + ", les liens sont interdits sur ce serveur !",
                    color=0xFF4500
                )
                await message.channel.send(embed=warn_e, delete_after=5)

                if action == "kick":
                    try:
                        await member.kick(reason="[AntiLink] Lien posté")
                    except Exception:
                        pass
                elif action == "ban":
                    try:
                        await member.ban(reason="[AntiLink] Lien posté", delete_message_days=0)
                    except Exception:
                        pass

                log_e = discord.Embed(
                    title="🔗 [AntiLink] Lien supprimé",
                    color=0xFF4500,
                    timestamp=datetime.now(timezone.utc)
                )
                log_e.add_field(
                    name="👤 Membre",
                    value=member.mention + "\n**" + member.display_name + "** · `" + str(member.id) + "`",
                    inline=True
                )
                log_e.add_field(name="📍 Salon",  value=message.channel.mention, inline=True)
                log_e.add_field(name="⚡ Action", value=action.upper(),          inline=True)
                log_e.add_field(
                    name="💬 Message supprimé",
                    value="`" + message.content[:200] + "`",
                    inline=False
                )
                log_e.set_footer(text="Serveur : " + message.guild.name)
                await send_log(message.guild, log_e)

    await bot.process_commands(message)


@bot.command(name="antilink", aliases=["al"])
@commands.has_permissions(manage_guild=True)
async def cmd_antilink(ctx, sous_cmd: str = "status", *, arg: str = ""):
    """Gère le système antilink du serveur."""
    cfg = antilink_config.setdefault(ctx.guild.id, {
        "enabled": False,
        "whitelist_roles": [],
        "whitelist_channels": [],
        "action": "delete"
    })
    sous_cmd = sous_cmd.lower()

    if sous_cmd == "on":
        cfg["enabled"] = True
        await ctx.send(embed=embed_success(
            "✅ AntiLink **activé** !\nLes liens seront automatiquement supprimés."
        ))

    elif sous_cmd == "off":
        cfg["enabled"] = False
        await ctx.send(embed=embed_success("✅ AntiLink **désactivé**."))

    elif sous_cmd == "action":
        valid = ["delete", "warn", "kick", "ban"]
        a = arg.lower().strip()
        if a not in valid:
            return await ctx.send(embed=embed_error(
                "Action invalide. Choix : `delete`, `warn`, `kick`, `ban`"
            ))
        cfg["action"] = a
        labels = {
            "delete": "🗑️ Suppression uniquement",
            "warn":   "⚠️ Avertissement",
            "kick":   "👢 Kick",
            "ban":    "🔨 Ban"
        }
        await ctx.send(embed=embed_success("Action AntiLink → **" + labels[a] + "**"))

    elif sous_cmd == "whitelist":
        parts = arg.split()
        if len(parts) < 1:
            return await ctx.send(embed=embed_error(
                "Usage : `.antilink whitelist role @role` ou `.antilink whitelist channel #salon`"
            ))
        sub = parts[0].lower()
        if sub == "role":
            if not ctx.message.role_mentions:
                return await ctx.send(embed=embed_error("Mentionne un rôle."))
            role = ctx.message.role_mentions[0]
            if role.id not in cfg["whitelist_roles"]:
                cfg["whitelist_roles"].append(role.id)
            await ctx.send(embed=embed_success(
                "✅ " + role.mention + " peut poster des liens."
            ))
        elif sub == "channel":
            if not ctx.message.channel_mentions:
                return await ctx.send(embed=embed_error("Mentionne un salon."))
            ch = ctx.message.channel_mentions[0]
            if ch.id not in cfg["whitelist_channels"]:
                cfg["whitelist_channels"].append(ch.id)
            await ctx.send(embed=embed_success(
                "✅ Les liens sont autorisés dans " + ch.mention + "."
            ))

    elif sous_cmd == "unwhitelist":
        parts = arg.split()
        sub = parts[0].lower() if parts else ""
        if sub == "role":
            if not ctx.message.role_mentions:
                return await ctx.send(embed=embed_error("Mentionne un rôle."))
            role = ctx.message.role_mentions[0]
            cfg["whitelist_roles"] = [r for r in cfg["whitelist_roles"] if r != role.id]
            await ctx.send(embed=embed_success("✅ " + role.mention + " retiré de la whitelist."))
        elif sub == "channel":
            if not ctx.message.channel_mentions:
                return await ctx.send(embed=embed_error("Mentionne un salon."))
            ch = ctx.message.channel_mentions[0]
            cfg["whitelist_channels"] = [c for c in cfg["whitelist_channels"] if c != ch.id]
            await ctx.send(embed=embed_success("✅ " + ch.mention + " retiré de la whitelist."))

    else:  # status
        enabled   = cfg.get("enabled", False)
        act       = cfg.get("action", "delete")
        act_label = {"delete": "🗑️ Suppression", "warn": "⚠️ Avertissement",
                     "kick": "👢 Kick", "ban": "🔨 Ban"}.get(act, act)
        wl_roles  = [ctx.guild.get_role(r) for r in cfg.get("whitelist_roles", [])
                     if ctx.guild.get_role(r)]
        wl_chans  = [ctx.guild.get_channel(c) for c in cfg.get("whitelist_channels", [])
                     if ctx.guild.get_channel(c)]
        e = discord.Embed(title="🔗 AntiLink — Statut", color=0x5865F2)
        e.add_field(name="État",   value="✅ Activé" if enabled else "❌ Désactivé", inline=True)
        e.add_field(name="Action", value=act_label,                                  inline=True)
        e.add_field(
            name="Rôles whitelist",
            value=", ".join(r.mention for r in wl_roles) or "Aucun",
            inline=False
        )
        e.add_field(
            name="Salons whitelist",
            value=", ".join(c.mention for c in wl_chans) or "Aucun",
            inline=False
        )
        e.add_field(name="Commandes", value=(
            "`.antilink on` / `.antilink off`\n"
            "`.antilink action delete|warn|kick|ban`\n"
            "`.antilink whitelist role @role`\n"
            "`.antilink whitelist channel #salon`\n"
            "`.antilink unwhitelist role/channel ...`"
        ), inline=False)
        await ctx.send(embed=e)



# ═══════════════════════════════════════════════════════════════
#  COMMANDE — .bl (BLACKLIST)
# ═══════════════════════════════════════════════════════════════

# Stockage : guild_id → {user_id → {"raison": str, "par": str, "date": str}}
blacklist_data: dict[int, dict[int, dict]] = {}

@bot.group(name="bl", invoke_without_command=True)
@commands.has_permissions(manage_messages=True)
async def cmd_bl(ctx):
    """Affiche la blacklist du serveur."""
    guild_bl = blacklist_data.get(ctx.guild.id, {})
    if not guild_bl:
        return await ctx.send(embed=embed_success("La blacklist est vide."))
    e = discord.Embed(
        title=f"🚫  Blacklist — {ctx.guild.name} ({len(guild_bl)} membre(s))",
        color=0xFF0000,
        timestamp=datetime.now(timezone.utc)
    )
    lines = []
    for uid, info in list(guild_bl.items())[:20]:
        m = ctx.guild.get_member(uid)
        name = m.mention if m else f"`{uid}`"
        lines.append(f"• {name} — **{info.get('raison','?')}** *(par {info.get('par','?')} le {info.get('date','?')})*")
    e.description = "\n".join(lines)
    if len(guild_bl) > 20:
        e.set_footer(text=f"Affichage limité à 20 sur {len(guild_bl)}")
    await ctx.send(embed=e)

@cmd_bl.command(name="add")
@commands.has_permissions(manage_messages=True)
async def cmd_bl_add(ctx, member: discord.Member, *, raison: str = "Aucune raison"):
    """Ajoute un membre à la blacklist. Usage : .bl add @user [raison]"""
    guild_bl = blacklist_data.setdefault(ctx.guild.id, {})
    if member.id in guild_bl:
        return await ctx.send(embed=embed_error(f"{member.mention} est déjà dans la blacklist."))
    guild_bl[member.id] = {
        "raison": raison,
        "par":    str(ctx.author),
        "date":   datetime.now(timezone.utc).strftime("%d/%m/%Y"),
    }
    e = discord.Embed(
        title="🚫  Membre blacklisté",
        color=0xFF0000,
        timestamp=datetime.now(timezone.utc)
    )
    e.add_field(name="👤 Membre",   value=member.mention, inline=True)
    e.add_field(name="🛡️ Par",      value=format_staff(ctx.author), inline=True)
    e.add_field(name="📋 Raison",   value=raison, inline=False)
    e.set_thumbnail(url=member.display_avatar.url)
    await ctx.send(embed=e)
    await send_log(ctx.guild, discord.Embed(
        title="🚫 [BOT] Blacklist — Ajout",
        description=f"{ctx.author.mention} a blacklisté {member.mention}\nRaison : {raison}",
        color=0xFF0000, timestamp=datetime.now(timezone.utc)
    ))

@cmd_bl.command(name="remove", aliases=["del", "rm"])
@commands.has_permissions(manage_messages=True)
async def cmd_bl_remove(ctx, member: discord.Member):
    """Retire un membre de la blacklist. Usage : .bl remove @user"""
    guild_bl = blacklist_data.get(ctx.guild.id, {})
    if member.id not in guild_bl:
        return await ctx.send(embed=embed_error(f"{member.mention} n'est pas dans la blacklist."))
    del guild_bl[member.id]
    await ctx.send(embed=embed_success(f"{member.mention} retiré de la blacklist."))
    await send_log(ctx.guild, discord.Embed(
        title="✅ [BOT] Blacklist — Retrait",
        description=f"{ctx.author.mention} a retiré {member.mention} de la blacklist.",
        color=0x00FF88, timestamp=datetime.now(timezone.utc)
    ))

@cmd_bl.command(name="check")
@commands.has_permissions(manage_messages=True)
async def cmd_bl_check(ctx, member: discord.Member):
    """Vérifie si un membre est blacklisté. Usage : .bl check @user"""
    guild_bl = blacklist_data.get(ctx.guild.id, {})
    if member.id not in guild_bl:
        return await ctx.send(embed=embed_success(f"{member.mention} n'est **pas** dans la blacklist."))
    info = guild_bl[member.id]
    e = discord.Embed(
        title="🚫  Membre blacklisté",
        color=0xFF0000,
        timestamp=datetime.now(timezone.utc)
    )
    e.add_field(name="👤 Membre",  value=member.mention, inline=True)
    e.add_field(name="📋 Raison",  value=info.get("raison", "?"), inline=False)
    e.add_field(name="🛡️ Par",     value=info.get("par", "?"),    inline=True)
    e.add_field(name="📅 Date",    value=info.get("date", "?"),   inline=True)
    e.set_thumbnail(url=member.display_avatar.url)
    await ctx.send(embed=e)

# ═══════════════════════════════════════════════════════════════
#  COMMANDES SLASH — GESTION DES LICENCES (OWNER ONLY)
# ═══════════════════════════════════════════════════════════════
import secrets, string

KEYS_FILE = "licences.json"

def _lic_load() -> dict:
    if os.path.exists(KEYS_FILE):
        with open(KEYS_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}

def _lic_save(data: dict):
    with open(KEYS_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)

def _gen_key() -> str:
    chars = string.ascii_uppercase + string.digits
    return "-".join("".join(secrets.choice(chars) for _ in range(4)) for _ in range(4))


@bot.tree.command(name="genkey", description="[OWNER] Genere une cle de licence pour un acheteur")
@app_commands.describe(
    membre="L'acheteur qui recevra la cle en MP",
    type_licence="lifetime = a vie | monthly = 30 jours"
)
@app_commands.choices(type_licence=[
    app_commands.Choice(name="A vie (lifetime)", value="lifetime"),
    app_commands.Choice(name="Mensuel 30 jours (monthly)", value="monthly"),
])
async def slash_genkey(
    interaction: discord.Interaction,
    membre: discord.Member,
    type_licence: app_commands.Choice[str] = None
):
    if interaction.user.id != OWNER_ID:
        return await interaction.response.send_message(
            embed=discord.Embed(description="Commande reservee au proprietaire.", color=0xFF4444),
            ephemeral=True
        )

    await interaction.response.defer(ephemeral=True)

    import time as _time
    from datetime import datetime as _dt, timezone as _tz, timedelta as _td

    lt  = type_licence.value if type_licence else "lifetime"
    key = _gen_key()
    data = _lic_load()

    if lt == "monthly":
        expires_at  = int(_time.time()) + 30 * 86400
        expires_str = (_dt.now(_tz.utc) + _td(days=30)).strftime("%d/%m/%Y")
    else:
        expires_at  = -1
        expires_str = "Jamais (A vie)"

    data[key] = {
        "owner_discord_id": str(membre.id),
        "owner_tag":        str(membre),
        "type":             lt,
        "created_at":       int(_time.time()),
        "expires_at":       expires_at,
        "activated":        False,
        "guild_id":         None,
        "guild_name":       None,
        "activated_at":     None,
        "revoked":          False,
    }
    _lic_save(data)

    e = discord.Embed(title="Cle generee", color=0x00C853)
    e.add_field(name="Acheteur",   value=membre.mention,          inline=True)
    e.add_field(name="Type",       value=lt.capitalize(),         inline=True)
    e.add_field(name="Expiration", value=expires_str,             inline=True)
    e.add_field(name="Cle",        value="||`" + key + "`||",     inline=False)
    e.set_footer(text="La cle a ete envoyee en MP a l'acheteur.")
    await interaction.followup.send(embed=e, ephemeral=True)

    # ── Envoi du MP + fichier bot à l'acheteur ───────────────
    BOT_ZIP_PATH = "bot_client_livraison.zip"   # fichier à placer à côté de ton bot.py

    try:
        mp = discord.Embed(title="Ta licence est prete !", color=0x5865F2)
        mp.description = (
            "Merci pour ton achat ! Voici ta cle de licence et le fichier du bot.\n\n"
            "Cle : `" + key + "`\n"
            "Type : " + lt.capitalize() + "\n"
            "Expiration : " + expires_str + "\n\n"
            "Comment installer et activer ton bot :\n"
            "1) Dezippe le fichier joint\n"
            "2) Configure ton fichier `.env` (voir GUIDE.md)\n"
            "3) Lance le bot : `python run.py`\n"
            "4) Sur TON serveur Discord, tape :\n"
            "`.activate " + key + "`\n\n"
            "La cle ne fonctionne que sur UN seul serveur.\n"
            "L'activation est definitive et a usage unique.\n\n"
            "Support : reponds a ce message si tu as un probleme."
        )
        mp.set_footer(text="Conserve bien ta cle, elle ne peut pas etre regeneree.")

        # Envoi du fichier ZIP si disponible
        if os.path.exists(BOT_ZIP_PATH):
            await membre.send(
                embed=mp,
                file=discord.File(BOT_ZIP_PATH, filename="bot_discord.zip")
            )
        else:
            # Fallback : MP sans fichier + avertissement pour toi
            await membre.send(embed=mp)
            await interaction.followup.send(
                embed=discord.Embed(
                    description=(
                        "Le fichier `bot_client_livraison.zip` est introuvable.\n"
                        "Place-le dans le meme dossier que ton `bot.py` !\n"
                        "La cle a quand meme ete envoyee : `" + key + "`"
                    ),
                    color=0xFF9800
                ),
                ephemeral=True
            )
    except discord.Forbidden:
        await interaction.followup.send(
            embed=discord.Embed(
                description=(
                    "Impossible d'envoyer le MP a " + membre.mention + ".\n"
                    "Ses MP sont peut-etre fermes.\n"
                    "Cle generee : `" + key + "`"
                ),
                color=0xFF9800
            ),
            ephemeral=True
        )


@bot.tree.command(name="revokekey", description="[OWNER] Revoque une cle de licence")
@app_commands.describe(key="La cle a revoquer (XXXX-XXXX-XXXX-XXXX)")
async def slash_revokekey(interaction: discord.Interaction, key: str):
    if interaction.user.id != OWNER_ID:
        return await interaction.response.send_message(
            embed=discord.Embed(description="Commande reservee au proprietaire.", color=0xFF4444),
            ephemeral=True
        )
    data = _lic_load()
    key  = key.strip().upper()
    if key not in data:
        return await interaction.response.send_message(
            embed=discord.Embed(description="Cle introuvable.", color=0xFF4444),
            ephemeral=True
        )
    data[key]["revoked"] = True
    _lic_save(data)
    await interaction.response.send_message(
        embed=discord.Embed(
            description="Cle `" + key + "` revoquee. Le bot s'arretera au prochain redemarrage.",
            color=0x00C853
        ),
        ephemeral=True
    )


@bot.tree.command(name="keyinfo", description="[OWNER] Affiche les infos d'une cle")
@app_commands.describe(key="La cle a inspecter (XXXX-XXXX-XXXX-XXXX)")
async def slash_keyinfo(interaction: discord.Interaction, key: str):
    if interaction.user.id != OWNER_ID:
        return await interaction.response.send_message(
            embed=discord.Embed(description="Commande reservee au proprietaire.", color=0xFF4444),
            ephemeral=True
        )
    from datetime import datetime as _dt, timezone as _tz
    data = _lic_load()
    key  = key.strip().upper()
    if key not in data:
        return await interaction.response.send_message(
            embed=discord.Embed(description="Cle introuvable.", color=0xFF4444),
            ephemeral=True
        )
    d      = data[key]
    exp    = _dt.fromtimestamp(d["expires_at"], tz=_tz.utc).strftime("%d/%m/%Y") if d["expires_at"] != -1 else "A vie"
    act_at = _dt.fromtimestamp(d["activated_at"], tz=_tz.utc).strftime("%d/%m/%Y %H:%M") if d["activated_at"] else "Non activee"
    e = discord.Embed(title="Info cle", color=0x5865F2)
    e.add_field(name="Acheteur",   value=d["owner_tag"] + " (" + d["owner_discord_id"] + ")", inline=False)
    e.add_field(name="Type",       value=d["type"].capitalize(), inline=True)
    e.add_field(name="Expiration", value=exp,                    inline=True)
    e.add_field(name="Activee",    value="Oui" if d["activated"] else "Non", inline=True)
    e.add_field(name="Serveur",    value=str(d["guild_name"] or "-") + " (" + str(d["guild_id"] or "-") + ")", inline=False)
    e.add_field(name="Activee le", value=act_at,                             inline=True)
    e.add_field(name="Revoquee",   value="Oui" if d["revoked"] else "Non",   inline=True)
    await interaction.response.send_message(embed=e, ephemeral=True)


@bot.tree.command(name="listkeys", description="[OWNER] Liste toutes les cles de licence")
async def slash_listkeys(interaction: discord.Interaction):
    if interaction.user.id != OWNER_ID:
        return await interaction.response.send_message(
            embed=discord.Embed(description="Commande reservee au proprietaire.", color=0xFF4444),
            ephemeral=True
        )
    data = _lic_load()
    if not data:
        return await interaction.response.send_message(
            embed=discord.Embed(description="Aucune cle generee.", color=0x5865F2),
            ephemeral=True
        )
    lines = []
    for k, v in data.items():
        if v["revoked"]:      status = "Revoquee"
        elif v["activated"]:  status = "Active"
        else:                 status = "En attente"
        lines.append("`" + k + "` - " + v["owner_tag"] + " - " + v["type"] + " - " + status)
    desc = "\n".join(lines)
    if len(desc) > 4000:
        desc = desc[:4000] + "\n*(liste tronquee)*"
    e = discord.Embed(title=str(len(data)) + " cle(s)", description=desc, color=0x5865F2)
    await interaction.response.send_message(embed=e, ephemeral=True)


# ═══════════════════════════════════════════════════════════════
#  SETUP_SPACE — Structure serveur Space Bot V2
# ═══════════════════════════════════════════════════════════════

# ── Structure des salons ─────────────────────────────────────
# (cat_name, is_private, [(chan_name, type, topic)])


# ═══════════════════════════════════════════════════════════════
#  SETUP_SPACE — Structure serveur Space Bot V2
# ═══════════════════════════════════════════════════════════════

# ── Structure des salons ─────────────────────────────────────
# (cat_name, is_private, [(chan_name, type, topic)])
SPACE_STRUCTURE = [
    ("━━━━ 🌌 SPACE BOT V2 ━━━━", False, []),
    ("🌐 · ACCUEIL", False, [
        ("📢・annonces",         "text",  "Annonces officielles du serveur Space Bot V2."),
        ("📋・règlement",        "text",  "Règles du serveur — à lire avant tout."),
        ("🎯・présentation",     "text",  "Présente-toi à la communauté !"),
        ("💡・faq",              "text",  "Questions fréquentes sur le bot et les achats."),
        ("📰・mises-à-jour",     "text",  "Changelog et nouvelles versions du bot."),
        ("🔔・notifications",    "text",  "Active les notifications ici."),
    ]),
    ("━━━━━━━━━━━━━━━━━━━━━━━", False, []),
    ("🤖 · LE BOT", False, [
        ("🛍️・présentation-bot", "text",  "Découvrez Space Bot V2 et toutes ses fonctionnalités."),
        ("📸・démonstrations",   "text",  "Captures d'écran et démos des commandes."),
        ("⭐・avis-clients",     "text",  "Retours et avis de nos acheteurs."),
        ("🔧・fonctionnalités",  "text",  "Liste complète des features de Space Bot V2."),
        ("📜・commandes",        "text",  "Documentation de toutes les commandes disponibles."),
    ]),
    ("━━━━━━━━━━━━━━━━━━━━━━━", False, []),
    ("💰 · ACHATS & LICENCES", False, [
        ("🏷️・tarifs",           "text",  "Grille tarifaire officielle — lifetime & mensuel."),
        ("🛒・commande-bot",     "text",  "Passe ta commande ici ou ouvre un ticket."),
        ("🎁・offres-spéciales", "text",  "Promotions et offres exclusives."),
        ("🔑・activation",       "text",  "Comment activer ta licence Space Bot V2."),
    ]),
    ("━━━━━━━━━━━━━━━━━━━━━━━", False, []),
    ("🎫 · SUPPORT", False, [
        ("📩・ouvrir-un-ticket", "text",  "Clique pour ouvrir un ticket de support ou achat."),
        ("📚・guides",           "text",  "Guides d'installation et de configuration."),
        ("❓・aide-rapide",      "text",  "Pose tes questions rapides ici."),
        ("🐛・signaler-bug",     "text",  "Signale un bug ou un problème technique."),
    ]),
    ("━━━━━━━━━━━━━━━━━━━━━━━", False, []),
    ("💬 · COMMUNAUTÉ", False, [
        ("💬・général",          "text",  "Discussion générale de la communauté."),
        ("🤝・partenariats",     "text",  "Propositions de partenariats."),
        ("🎉・giveaways",        "text",  "Tirages au sort et concours."),
        ("🖼️・médias",           "text",  "Partage tes setups, screens, etc."),
        ("🎵・musique",          "voice", None),
        ("🔊・vocal-général",    "voice", None),
        ("🎮・vocal-gaming",     "voice", None),
    ]),
    ("━━━━━━━━━━━━━━━━━━━━━━━", False, []),
    ("⭐ · CLIENTS VIP", True, [
        ("👑・vip-lounge",       "text",  "Salon exclusif réservé aux clients VIP."),
        ("🚀・mises-à-jour-vip", "text",  "Updates en avant-première pour les VIP."),
        ("💎・avantages-vip",    "text",  "Vos avantages exclusifs en tant que client."),
        ("🔊・vocal-vip",        "voice", None),
    ]),
    ("━━━━━━━━━━━━━━━━━━━━━━━", False, []),
    ("🔒 · STAFF INTERNE", True, [
        ("📋・staff-général",    "text",  "Discussions internes de l'équipe."),
        ("⚙️・bot-commands",     "text",  "Commandes staff et modération."),
        ("📊・statistiques",     "text",  "Statistiques des ventes et du serveur."),
        ("🎫・tickets-log",      "text",  "Logs des tickets fermés."),
        ("📝・notes-clients",    "text",  "Notes et suivi des clients."),
        ("🔊・vocal-staff",      "voice", None),
    ]),
]

# ── Rôles à créer ────────────────────────────────────────────
# (name, color_hex, hoist, mentionable, permissions_preset)
SPACE_ROLES = [
    ("━━━ DIRECTION ━━━",   0x2c2f33, False, False, "none"),
    ("👑 Fondateur",        0xFFD700, True,  False, "admin"),
    ("🌟 Co-Fondateur",     0xFFA500, True,  False, "admin"),
    ("⚙️ Développeur",      0x7289DA, True,  False, "mod"),
    ("━━━ STAFF ━━━",       0x2c2f33, False, False, "none"),
    ("🔨 Administrateur",   0xFF4444, True,  True,  "mod"),
    ("🛡️ Modérateur",       0xFF6B35, True,  True,  "mod"),
    ("🎫 Support",          0x5865F2, True,  True,  "support"),
    ("━━━ CLIENTS ━━━",     0x2c2f33, False, False, "none"),
    ("💎 Client Lifetime",  0xE91E63, True,  False, "client"),
    ("🔑 Client Mensuel",   0x9C27B0, True,  False, "client"),
    ("⭐ VIP",              0xF1C40F, True,  False, "client"),
    ("━━━ MEMBRES ━━━",     0x2c2f33, False, False, "none"),
    ("✅ Vérifié",          0x2ECC71, False, False, "basic"),
    ("👥 Membre",           0x95A5A6, False, False, "basic"),
    ("🤖 Bot",              0x99AAB5, False, False, "none"),
]

SPACE_PERMS = {
    "admin":   discord.Permissions(administrator=True),
    "mod":     discord.Permissions(
                   manage_messages=True, kick_members=True, ban_members=True,
                   manage_channels=True, manage_roles=False, view_channel=True,
                   send_messages=True, read_message_history=True, manage_nicknames=True),
    "support": discord.Permissions(
                   manage_messages=True, view_channel=True,
                   send_messages=True, read_message_history=True),
    "client":  discord.Permissions(
                   view_channel=True, send_messages=True, read_message_history=True,
                   add_reactions=True, use_external_emojis=True, attach_files=True),
    "basic":   discord.Permissions(
                   view_channel=True, send_messages=True, read_message_history=True,
                   add_reactions=True, attach_files=True),
    "none":    discord.Permissions(view_channel=False, send_messages=False),
}


@bot.command(name="setup_space")
@commands.has_permissions(administrator=True)
async def cmd_setup_space(ctx):
    """Cree toute la structure salons + roles pour un serveur Space Bot V2."""
    g = ctx.guild

    if not g.me.guild_permissions.administrator:
        return await ctx.send(embed=embed_error(
            "J'ai besoin de la permission **Administrateur** pour utiliser `.setup_space`."
        ))

    # ── Confirmation ─────────────────────────────────────────
    total_chans = sum(len(c[2]) for c in SPACE_STRUCTURE)
    nb_cats = len([c for c in SPACE_STRUCTURE if not c[0].startswith("━━━")])
    confirm_embed = discord.Embed(
        title="🌌  Setup Space Bot V2 — Confirmation",
        description=(
            "Cette commande va créer :\n"
            f"**📁 {nb_cats} catégories** + **{total_chans} salons**\n"
            f"**🎭 {len(SPACE_ROLES)} rôles** configurés\n\n"
            "Les éléments déjà existants seront ignorés.\n\n"
            "Clique ✅ pour confirmer ou ❌ pour annuler. *(30s)*"
        ),
        color=0x5865F2,
        timestamp=datetime.now(timezone.utc)
    )
    confirm_msg = await ctx.send(embed=confirm_embed)
    await confirm_msg.add_reaction("✅")
    await confirm_msg.add_reaction("❌")

    def check(reaction, user):
        return (user == ctx.author
                and str(reaction.emoji) in ["✅", "❌"]
                and reaction.message.id == confirm_msg.id)

    try:
        reaction, _ = await bot.wait_for("reaction_add", timeout=30.0, check=check)
    except asyncio.TimeoutError:
        return await confirm_msg.edit(embed=discord.Embed(
            description="⏰ Temps écoulé. Commande annulée.", color=0xFFA500
        ))

    if str(reaction.emoji) == "❌":
        return await confirm_msg.edit(embed=discord.Embed(
            description="❌ Annulé.", color=0xFFA500
        ))

    # ── Lancement ────────────────────────────────────────────
    prog = await ctx.send(embed=discord.Embed(
        title="🌌  Création du serveur Space Bot V2...",
        description="⏳ Étape 1/2 — Création des **rôles** en cours...",
        color=0x5865F2,
        timestamp=datetime.now(timezone.utc)
    ))

    # ════════════════════════════════════════════════════════
    #  ÉTAPE 1 — RÔLES
    # ════════════════════════════════════════════════════════
    created_roles = 0
    skipped_roles = 0
    role_errors   = 0
    role_map      = {}

    existing_role_names = {r.name for r in g.roles}

    for role_name, color_hex, hoist, mentionable, perm_key in SPACE_ROLES:
        if role_name in existing_role_names:
            existing = discord.utils.get(g.roles, name=role_name)
            if existing:
                role_map[role_name] = existing
            skipped_roles += 1
            continue
        try:
            perms = SPACE_PERMS.get(perm_key, SPACE_PERMS["none"])
            new_role = await g.create_role(
                name=role_name,
                color=discord.Color(color_hex),
                hoist=hoist,
                mentionable=mentionable,
                permissions=perms,
                reason=f".setup_space par {ctx.author}"
            )
            role_map[role_name] = new_role
            created_roles += 1
            await asyncio.sleep(0.4)
        except Exception:
            role_errors += 1

    await prog.edit(embed=discord.Embed(
        title="🌌  Création du serveur Space Bot V2...",
        description=(
            f"✅ Rôles : **{created_roles}** créés, **{skipped_roles}** ignorés\n"
            "⏳ Étape 2/2 — Création des **catégories & salons** en cours..."
        ),
        color=0x5865F2,
        timestamp=datetime.now(timezone.utc)
    ))

    # ════════════════════════════════════════════════════════
    #  ÉTAPE 2 — CATÉGORIES & SALONS
    # ════════════════════════════════════════════════════════
    created_cats  = 0
    skipped_cats  = 0
    created_chans = 0
    skipped_chans = 0
    chan_errors   = 0

    staff_role_keys  = ["👑 Fondateur", "🌟 Co-Fondateur", "⚙️ Développeur",
                        "🔨 Administrateur", "🛡️ Modérateur", "🎫 Support"]
    client_role_keys = ["💎 Client Lifetime", "🔑 Client Mensuel", "⭐ VIP"]

    staff_roles_objs  = [role_map[k] for k in staff_role_keys  if k in role_map]
    client_roles_objs = [role_map[k] for k in client_role_keys if k in role_map]

    for cat_name, is_private, channels in SPACE_STRUCTURE:

        # ── Overwrites selon type ─────────────────────────
        if cat_name.startswith("━━━"):
            overwrites = {g.default_role: discord.PermissionOverwrite(send_messages=False, view_channel=True)}
        elif is_private and "VIP" in cat_name:
            overwrites = {g.default_role: discord.PermissionOverwrite(view_channel=False)}
            for r in staff_roles_objs:
                overwrites[r] = discord.PermissionOverwrite(view_channel=True, send_messages=True)
            for r in client_roles_objs:
                overwrites[r] = discord.PermissionOverwrite(view_channel=True, send_messages=True)
            overwrites[g.me] = discord.PermissionOverwrite(view_channel=True, send_messages=True)
        elif is_private:
            overwrites = {g.default_role: discord.PermissionOverwrite(view_channel=False)}
            for r in staff_roles_objs:
                overwrites[r] = discord.PermissionOverwrite(view_channel=True, send_messages=True)
            overwrites[g.me] = discord.PermissionOverwrite(view_channel=True, send_messages=True)
        else:
            overwrites = {g.default_role: discord.PermissionOverwrite(view_channel=True)}

        # ── Catégorie ─────────────────────────────────────
        cat = discord.utils.get(g.categories, name=cat_name)
        if cat is None:
            try:
                cat = await g.create_category(
                    cat_name, overwrites=overwrites,
                    reason=f".setup_space par {ctx.author}"
                )
                created_cats += 1
                await asyncio.sleep(0.5)
            except Exception:
                chan_errors += 1
                continue
        else:
            skipped_cats += 1

        # ── Salons ────────────────────────────────────────
        for chan_name, chan_type, topic in channels:
            existing = discord.utils.get(g.channels, name=chan_name, category=cat)
            if existing:
                skipped_chans += 1
                continue
            try:
                if chan_type == "voice":
                    await g.create_voice_channel(
                        chan_name, category=cat,
                        reason=f".setup_space par {ctx.author}"
                    )
                else:
                    await g.create_text_channel(
                        chan_name, category=cat,
                        topic=topic or "",
                        reason=f".setup_space par {ctx.author}"
                    )
                created_chans += 1
                await asyncio.sleep(0.5)
            except Exception:
                chan_errors += 1

    # ════════════════════════════════════════════════════════
    #  RÉSUMÉ FINAL
    # ════════════════════════════════════════════════════════
    errors_total = role_errors + chan_errors
    desc = (
        "**🎭 Rôles**\n"
        f"╠ ✅ Créés : **{created_roles}**\n"
        f"╚ ⏭️ Ignorés : **{skipped_roles}**\n\n"
        "**📁 Catégories**\n"
        f"╠ ✅ Créées : **{created_cats}**\n"
        f"╚ ⏭️ Ignorées : **{skipped_cats}**\n\n"
        "**💬 Salons**\n"
        f"╠ ✅ Créés : **{created_chans}**\n"
        f"╚ ⏭️ Ignorés : **{skipped_chans}**\n"
    )
    if errors_total:
        desc += f"\n**❌ Erreurs :** {errors_total} (permissions manquantes ?)\n"
    desc += (
        "\n**Prochaines étapes :**\n"
        "1️⃣ Configure `.ticket setup` pour le panel de tickets\n"
        "2️⃣ Configure `.setlogs #salon` pour les logs\n"
        "3️⃣ Configure `.autorole set @Membre` pour l'autorole\n"
        "4️⃣ Personnalise les salons à ton image 🎨"
    )

    await prog.edit(embed=discord.Embed(
        title="✅  Serveur Space Bot V2 prêt !",
        description=desc,
        color=0x00FF88,
        timestamp=datetime.now(timezone.utc)
    ))

    log_e = discord.Embed(title="🌌 [BOT] +setup_space exécuté", color=0x5865F2, timestamp=datetime.now(timezone.utc))
    log_e.add_field(name="🛡️ Staff",        value=format_staff(ctx.author), inline=True)
    log_e.add_field(name="🎭 Rôles créés",  value=str(created_roles),       inline=True)
    log_e.add_field(name="📁 Catégories",   value=str(created_cats),        inline=True)
    log_e.add_field(name="💬 Salons créés", value=str(created_chans),       inline=True)
    log_e.set_footer(text=f"Serveur : {g.name}")
    await send_log(g, log_e)


@cmd_setup_space.error
async def cmd_setup_space_error(ctx, error):
    if isinstance(error, commands.MissingPermissions):
        await ctx.send(embed=embed_error(
            "Tu as besoin de la permission **Administrateur** pour utiliser `.setup_space`."
        ))


# ═══════════════════════════════════════════════════════════════
#  TICKET — CATÉGORIES CONFIGURABLES PAR SERVEUR
# ═══════════════════════════════════════════════════════════════
# guild_id → [ {emoji, label, description, category_id} ]
ticket_categories_config: dict[int, list] = {}

# Catégories par défaut si aucune config personnalisée
DEFAULT_TICKET_CATEGORIES = [
    {"emoji": "🛒", "label": "Achat / Commande",  "description": "Tu veux acheter ou commander quelque chose"},
    {"emoji": "🛠️", "label": "Support technique", "description": "Tu as un problème technique avec le bot"},
    {"emoji": "💬", "label": "Question générale", "description": "Une question ou une demande d'info"},
    {"emoji": "🤝", "label": "Partenariat",       "description": "Proposer un partenariat"},
    {"emoji": "🐛", "label": "Signaler un bug",   "description": "Tu as trouvé un bug à signaler"},
    {"emoji": "⚙️", "label": "Autre",             "description": "Autre demande non listée ci-dessus"},
]


class TicketCategorySelect(discord.ui.Select):
    """Menu déroulant pour choisir la catégorie de ticket (persistant)."""
    def __init__(self, guild_id: int = 0):
        cats = ticket_categories_config.get(guild_id, DEFAULT_TICKET_CATEGORIES)
        options = [
            discord.SelectOption(
                label=c["label"],
                value=str(i),
                description=c["description"][:100],
                emoji=c["emoji"]
            )
            for i, c in enumerate(cats)
        ] or [discord.SelectOption(label="Chargement…", value="0", description="Réessaie")]
        super().__init__(
            placeholder="📂  Choisir le type de ticket…",
            min_values=1, max_values=1,
            options=options,
            custom_id="tkt_category_select"
        )

    async def callback(self, interaction: discord.Interaction):
        guild = interaction.guild
        user  = interaction.user
        cfg   = ticket_config.get(guild.id, {})

        # Recharger les catégories dynamiquement depuis le guild
        cats     = ticket_categories_config.get(guild.id, DEFAULT_TICKET_CATEGORIES)
        chosen_i = int(self.values[0])
        if chosen_i >= len(cats):
            return await interaction.response.send_message(
                "❌ Catégorie invalide, utilise `.tktcat panel` pour mettre à jour le panel.", ephemeral=True
            )
        chosen = cats[chosen_i]

        # Vérif : ticket déjà ouvert
        for ch_id, info in active_tickets.items():
            if info["user_id"] == user.id and info["guild_id"] == guild.id:
                ch = guild.get_channel(ch_id)
                if ch:
                    return await interaction.response.send_message(
                        f"Tu as déjà un ticket ouvert : {ch.mention}", ephemeral=True
                    )

        # ── Catégorie Discord ─────────────────────────────────
        cat_id = cfg.get("category_id")
        cat    = None
        if cat_id:
            cat = guild.get_channel(cat_id)
            if cat is None:
                for channel in guild.categories:
                    if "ticket" in channel.name.lower() or "support" in channel.name.lower():
                        cat = channel
                        ticket_config[guild.id]["category_id"] = cat.id
                        break

        # Compteur
        ticket_counter[guild.id] = ticket_counter.get(guild.id, 0) + 1
        number = ticket_counter[guild.id]

        # ── Permissions ───────────────────────────────────────
        overwrites = {
            guild.default_role: discord.PermissionOverwrite(read_messages=False),
            user:               discord.PermissionOverwrite(
                read_messages=True, send_messages=True, attach_files=True, embed_links=True
            ),
            guild.me:           discord.PermissionOverwrite(
                read_messages=True, send_messages=True, manage_channels=True
            ),
        }

        STAFF_KEYWORDS = [
            "fondateur", "owner", "co-fondateur", "cofondateur",
            "administrateur", "admin", "responsable", "developpeur", "dev",
            "moderateur", "modo", "mod", "adjoint", "helper", "support",
            "stagiaire", "graphiste", "animateur", "anim",
        ]

        def _is_staff_role(role: discord.Role) -> bool:
            if role.is_default() or role.managed:
                return False
            name = unicodedata.normalize("NFD", role.name.lower())
            name = "".join(c for c in name if unicodedata.category(c) != "Mn")
            return any(kw in name for kw in STAFF_KEYWORDS)

        staff_ow = discord.PermissionOverwrite(
            read_messages=True, send_messages=True,
            attach_files=True, embed_links=True,
            manage_messages=True, read_message_history=True
        )
        for role in guild.roles:
            if _is_staff_role(role) and role not in overwrites:
                overwrites[role] = staff_ow

        support_rid = cfg.get("support_role_id")
        if support_rid:
            sr = guild.get_role(support_rid)
            if sr and sr not in overwrites:
                overwrites[sr] = staff_ow

        # ── Création du salon ─────────────────────────────────
        chan_name = f"{chosen['emoji']}・ticket-{number:04d}-{user.name[:10]}"
        try:
            channel = await guild.create_text_channel(
                name=chan_name,
                category=cat,
                overwrites=overwrites,
                topic=f"[{chosen['label']}] Ticket #{number:04d} — {user} ({user.id})",
                reason=f"Ticket #{number:04d} ({chosen['label']}) par {user}"
            )
        except discord.Forbidden:
            return await interaction.response.send_message(
                "Je n'ai pas la permission de créer un salon.", ephemeral=True
            )
        except Exception as e:
            return await interaction.response.send_message(
                f"Erreur lors de la création du ticket : `{e}`", ephemeral=True
            )

        # ── Enregistrement ────────────────────────────────────
        active_tickets[channel.id] = {
            "user_id":    user.id,
            "guild_id":   guild.id,
            "claimed_by": None,
            "priority":   "low",
            "created_at": datetime.now(timezone.utc).strftime("%d/%m/%Y à %H:%M"),
            "number":     number,
            "category":   chosen["label"],
        }

        # ── Embed d'accueil du ticket ─────────────────────────
        p_color, p_label = PRIORITY_COLORS.get("low", (0x57F289, "🟢 Faible"))
        ticket_embed = discord.Embed(
            title=f"{chosen['emoji']}  Ticket #{number:04d} — {chosen['label']}",
            description=(
                f"Bienvenue {user.mention} !\n\n"
                f"**Catégorie :** {chosen['emoji']} {chosen['label']}\n"
                "Décris ta demande ci-dessous avec le maximum de détails.\n"
                "Le staff va te répondre dès que possible.\n\n"
                "━━━━━━━━━━━━━━━━━━━━━━━"
            ),
            color=p_color,
            timestamp=datetime.now(timezone.utc)
        )
        ticket_embed.add_field(name="👤 Membre",   value=user.mention, inline=True)
        ticket_embed.add_field(name="📂 Type",     value=f"{chosen['emoji']} {chosen['label']}", inline=True)
        ticket_embed.add_field(name="⚡ Priorité", value=p_label, inline=True)
        ticket_embed.set_thumbnail(url=user.display_avatar.url)
        ticket_embed.set_footer(text="Utilise les boutons ci-dessous pour gérer ce ticket")

        support_mention = ""
        if support_rid:
            sr = guild.get_role(support_rid)
            if sr:
                support_mention = f"{sr.mention} "

        await channel.send(
            content=f"{support_mention}{user.mention}",
            embed=ticket_embed,
            view=TicketControlView()
        )
        await interaction.response.send_message(
            f"✅ Ton ticket **{chosen['emoji']} {chosen['label']}** a été créé : {channel.mention}",
            ephemeral=True
        )


class TicketCategoryView(discord.ui.View):
    """View persistante avec le select menu de catégories."""
    def __init__(self, guild_id: int = 0):
        super().__init__(timeout=None)
        self.add_item(TicketCategorySelect(guild_id))


# ═══════════════════════════════════════════════════════════════
#  COMMANDE +tktcat — Configurer les catégories de tickets
# ═══════════════════════════════════════════════════════════════
@bot.group(name="tktcat", invoke_without_command=True)
@commands.has_permissions(administrator=True)
async def cmd_tktcat(ctx):
    """Gestion des catégories de tickets."""
    guild_id = ctx.guild.id
    cats = ticket_categories_config.get(guild_id, DEFAULT_TICKET_CATEGORIES)
    e = discord.Embed(
        title="📂  Catégories de tickets configurées",
        color=0x5865F2,
        timestamp=datetime.now(timezone.utc)
    )
    lines = []
    for i, c in enumerate(cats):
        lines.append(f"`{i+1}.` {c['emoji']} **{c['label']}** — *{c['description']}*")
    e.description = "\n".join(lines)
    e.add_field(name="📝 Commandes", inline=False, value=(
        "`.tktcat add <emoji> <label> | <description>` — Ajouter une catégorie\n"
        "`.tktcat remove <numéro>` — Supprimer une catégorie\n"
        "`.tktcat reset` — Remettre les catégories par défaut\n"
        "`.tktcat panel` — Mettre à jour le panel de tickets avec les catégories"
    ))
    await ctx.send(embed=e)


@cmd_tktcat.command(name="add")
@commands.has_permissions(administrator=True)
async def cmd_tktcat_add(ctx, emoji: str, *, rest: str):
    """Ajoute une catégorie. Format : +tktcat add <emoji> <label> | <description>"""
    if "|" not in rest:
        return await ctx.send(embed=embed_error(
            "Format : `.tktcat add 🎮 Nom de la catégorie | Description courte`"
        ))
    label, desc = [x.strip() for x in rest.split("|", 1)]
    if not label or not desc:
        return await ctx.send(embed=embed_error("Le label et la description ne peuvent pas être vides."))

    guild_id = ctx.guild.id
    if guild_id not in ticket_categories_config:
        ticket_categories_config[guild_id] = list(DEFAULT_TICKET_CATEGORIES)

    cats = ticket_categories_config[guild_id]
    if len(cats) >= 25:
        return await ctx.send(embed=embed_error("Maximum 25 catégories. Supprime-en une d'abord."))

    cats.append({"emoji": emoji, "label": label, "description": desc[:100]})
    await ctx.send(embed=embed_success(
        f"Catégorie **{emoji} {label}** ajoutée ! (`{len(cats)}` catégories au total)\n"
        f"Utilise `.tktcat panel` pour mettre à jour le panel."
    ))


@cmd_tktcat.command(name="remove")
@commands.has_permissions(administrator=True)
async def cmd_tktcat_remove(ctx, numero: int):
    """Supprime une catégorie par son numéro."""
    guild_id = ctx.guild.id
    cats = ticket_categories_config.get(guild_id, list(DEFAULT_TICKET_CATEGORIES))
    if not 1 <= numero <= len(cats):
        return await ctx.send(embed=embed_error(f"Numéro invalide. Il y a **{len(cats)}** catégories."))
    removed = cats.pop(numero - 1)
    ticket_categories_config[guild_id] = cats
    await ctx.send(embed=embed_success(
        f"Catégorie **{removed['emoji']} {removed['label']}** supprimée."
    ))


@cmd_tktcat.command(name="reset")
@commands.has_permissions(administrator=True)
async def cmd_tktcat_reset(ctx):
    """Remet les catégories par défaut."""
    ticket_categories_config.pop(ctx.guild.id, None)
    await ctx.send(embed=embed_success(
        "Catégories remises par défaut. Utilise `.tktcat panel` pour mettre à jour le panel."
    ))


@cmd_tktcat.command(name="panel")
@commands.has_permissions(administrator=True)
async def cmd_tktcat_panel(ctx, *, titre: str = ""):
    """Envoie un panel de tickets avec le select menu de catégories dans ce salon."""
    cfg         = ticket_config.get(ctx.guild.id, {})
    support_rid = cfg.get("support_role_id")
    support_str = ""
    if support_rid:
        sr = ctx.guild.get_role(support_rid)
        if sr:
            support_str = f"\nNotre équipe **{sr.name}** te répondra rapidement."

    cats = ticket_categories_config.get(ctx.guild.id, DEFAULT_TICKET_CATEGORIES)
    cats_list = "\n".join(f"{c['emoji']} **{c['label']}** — {c['description']}" for c in cats)

    title = titre or "🎫  Support & Aide"
    e = discord.Embed(
        title=title,
        description=(
            "Besoin d'aide ou tu as une demande ?\n"
            f"Sélectionne une catégorie dans le menu ci-dessous.{support_str}\n\n"
            "━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"{cats_list}\n"
            "━━━━━━━━━━━━━━━━━━━━━━━\n"
            "• Un seul ticket actif par membre\n"
            "• Sois précis dans ta demande"
        ),
        color=0x5865F2,
        timestamp=datetime.now(timezone.utc)
    )
    e.set_footer(text=ctx.guild.name)
    if ctx.guild.icon:
        e.set_thumbnail(url=ctx.guild.icon.url)

    try:
        await ctx.message.delete()
    except Exception:
        pass
    await ctx.send(embed=e, view=TicketCategoryView(ctx.guild.id))


# ═══════════════════════════════════════════════════════════════
#  SYSTÈME DE GIVEAWAY
# ═══════════════════════════════════════════════════════════════
# Structure en mémoire :
#   giveaways[message_id] = {
#       guild_id, channel_id, host_id, prize, winners_count,
#       end_time (timestamp UTC float), participants (set[int]),
#       ended (bool), winner_ids (list[int])
#   }
import random
import time as _time

giveaways: dict[int, dict] = {}   # message_id → données du giveaway


def _gw_save():
    """Sauvegarde les giveaways dans le fichier de config JSON."""
    serializable = {}
    for mid, data in giveaways.items():
        serializable[str(mid)] = {
            **data,
            "participants": list(data["participants"]),
        }
    _set("giveaways", serializable)

def _gw_load():
    """Charge les giveaways depuis le fichier de config JSON au démarrage."""
    raw = _get("giveaways", {})
    for mid_str, data in raw.items():
        data["participants"] = set(data.get("participants", []))
        giveaways[int(mid_str)] = data


def _parse_duration(s: str) -> int | None:
    """Convertit '10m', '2h', '1d', '30s' etc. en secondes. Retourne None si invalide."""
    s = s.strip().lower()
    units = {"s": 1, "m": 60, "h": 3600, "d": 86400}
    m = re.fullmatch(r"(\d+)([smhd])", s)
    if not m:
        return None
    return int(m.group(1)) * units[m.group(2)]


def _format_remaining(seconds: float) -> str:
    """Affiche le temps restant de façon lisible."""
    s = max(0, int(seconds))
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m {s % 60}s"
    if s < 86400:
        h = s // 3600; m = (s % 3600) // 60
        return f"{h}h {m}m"
    d = s // 86400; h = (s % 86400) // 3600
    return f"{d}j {h}h"


def _gw_embed(data: dict, guild: discord.Guild) -> discord.Embed:
    """Construit l'embed affiché dans le salon du giveaway."""
    host = guild.get_member(data["host_id"])
    host_str = host.mention if host else f"<@{data['host_id']}>"
    nb = len(data["participants"])
    remaining = data["end_time"] - _time.time()

    if data["ended"]:
        winners = data.get("winner_ids", [])
        if winners:
            winners_str = " ".join(f"<@{w}>" for w in winners)
            desc = (
                f"🎉 **Gagnant(s) :** {winners_str}\n\n"
                f"Organisé par {host_str}"
            )
        else:
            desc = f"Personne n'a participé 😢\nOrganisé par {host_str}"
        color = 0x95A5A6
        title = f"🎊 GIVEAWAY TERMINÉ — {data['prize']}"
        footer = f"{nb} participant(s)"
    else:
        desc = (
            f"Clique sur 🎉 pour participer !\n\n"
            f"**Lots :** {data['prize']}\n"
            f"**Gagnant(s) :** {data['winners_count']}\n"
            f"**Temps restant :** {_format_remaining(remaining)}\n"
            f"**Organisé par :** {host_str}"
        )
        color = 0xF1C40F
        title = f"🎉 GIVEAWAY — {data['prize']}"
        footer = f"{nb} participant(s) • Se termine <t:{int(data['end_time'])}:R>"

    e = discord.Embed(title=title, description=desc, color=color,
                      timestamp=datetime.fromtimestamp(data["end_time"], tz=timezone.utc))
    e.set_footer(text=footer)
    return e


class GiveawayView(discord.ui.View):
    """Vue persistante avec le bouton de participation."""

    def __init__(self, message_id: int = 0):
        super().__init__(timeout=None)
        self.message_id = message_id

    @discord.ui.button(
        label="Participer", style=discord.ButtonStyle.primary,
        emoji="🎉", custom_id="persistent:gw_join"
    )
    async def join(self, interaction: discord.Interaction, button: discord.ui.Button):
        # Récupérer le giveaway depuis l'ID du message de l'interaction
        mid  = interaction.message.id
        data = giveaways.get(mid)
        if not data:
            return await interaction.response.send_message(
                "❌ Ce giveaway est introuvable ou a déjà été supprimé.", ephemeral=True
            )
        if data["ended"]:
            return await interaction.response.send_message(
                "❌ Ce giveaway est terminé.", ephemeral=True
            )
        uid = interaction.user.id
        if uid in data["participants"]:
            # Toggle : retirer la participation
            data["participants"].discard(uid)
            await interaction.response.send_message(
                "✅ Tu t'es **retiré** du giveaway.", ephemeral=True
            )
        else:
            data["participants"].add(uid)
            await interaction.response.send_message(
                f"🎉 Tu participes au giveaway **{data['prize']}** ! Bonne chance !", ephemeral=True
            )
        _gw_save()
        # Mettre à jour l'embed avec le nouveau compteur
        try:
            guild = interaction.guild
            await interaction.message.edit(embed=_gw_embed(data, guild), view=self)
        except Exception:
            pass


async def _end_giveaway(message_id: int, channel: discord.TextChannel):
    """Termine un giveaway : tire les gagnants et édite l'embed."""
    data = giveaways.get(message_id)
    if not data or data["ended"]:
        return
    data["ended"] = True
    participants = list(data["participants"])
    count        = min(data["winners_count"], len(participants))
    winners      = random.sample(participants, count) if count > 0 else []
    data["winner_ids"] = winners
    _gw_save()

    guild = channel.guild
    try:
        msg = await channel.fetch_message(message_id)
        view = discord.ui.View()             # vue vide (bouton désactivé)
        btn  = discord.ui.Button(label="Terminé", style=discord.ButtonStyle.secondary,
                                 emoji="🎊", disabled=True)
        view.add_item(btn)
        await msg.edit(embed=_gw_embed(data, guild), view=view)
    except Exception:
        pass

    if winners:
        winners_str = " ".join(f"<@{w}>" for w in winners)
        await channel.send(
            f"🎊 **Félicitations {winners_str} !**\n"
            f"Vous avez gagné **{data['prize']}** !\n"
            f"Organisé par <@{data['host_id']}> • [Voir le giveaway]({msg.jump_url if 'msg' in dir() else ''})"
        )
    else:
        await channel.send(
            f"😢 Le giveaway **{data['prize']}** s'est terminé sans participants.\n"
            f"Organisé par <@{data['host_id']}>"
        )


@tasks.loop(seconds=15)
async def giveaway_ticker():
    """Vérifie toutes les 15s si des giveaways doivent se terminer."""
    now = _time.time()
    to_end = [
        (mid, d) for mid, d in giveaways.items()
        if not d["ended"] and d["end_time"] <= now
    ]
    for mid, data in to_end:
        try:
            guild   = bot.get_guild(data["guild_id"])
            channel = guild.get_channel(data["channel_id"]) if guild else None
            if channel:
                await _end_giveaway(mid, channel)
        except Exception as e:
            print(f"[GIVEAWAY] Erreur fin automatique : {e}")

    # Mise à jour du temps restant sur les giveaways actifs toutes les ~30s
    # (on met à jour 1 giveaway sur 2 ticks pour éviter le flood d'éditions)
    active = [(mid, d) for mid, d in giveaways.items() if not d["ended"]]
    for mid, data in active:
        try:
            guild   = bot.get_guild(data["guild_id"])
            channel = guild.get_channel(data["channel_id"]) if guild else None
            if channel:
                msg = await channel.fetch_message(mid)
                await msg.edit(embed=_gw_embed(data, guild))
        except Exception:
            pass

@giveaway_ticker.before_loop
async def before_gw_ticker():
    await bot.wait_until_ready()


# ── Commandes Giveaway ────────────────────────────────────────

# ═══════════════════════════════════════════════════════════════
#  COMMANDE CL — Ajouter/Retirer un rôle à tous les membres
# ═══════════════════════════════════════════════════════════════

@bot.command(name="cl")
@commands.has_permissions(manage_roles=True)
@commands.bot_has_permissions(manage_roles=True)
async def cmd_cl(ctx, role: discord.Role, cible: str = "everyone"):
    """Ajoute un rôle à tous les membres. +cl @role [everyone|humans|bots]
    everyone = tous (défaut) | humans = humains uniquement | bots = bots uniquement"""

    # Filtrer les membres selon la cible
    cible = cible.lower()
    all_members = [m for m in ctx.guild.members if not m.bot] if cible == "humans" \
        else [m for m in ctx.guild.members if m.bot] if cible == "bots" \
        else ctx.guild.members

    # Vérif hiérarchie
    if role >= ctx.guild.me.top_role:
        return await ctx.send(embed=embed_error(
            f"Je ne peux pas attribuer {role.mention} car il est au-dessus de mon rôle."
        ))
    if role >= ctx.author.top_role and ctx.author != ctx.guild.owner:
        return await ctx.send(embed=embed_error(
            f"Tu ne peux pas attribuer {role.mention} car il est au-dessus de ton rôle."
        ))

    # Membres qui n'ont pas encore le rôle
    targets = [m for m in all_members if role not in m.roles]

    if not targets:
        return await ctx.send(embed=embed_success(
            f"Tous les membres ciblés ont déjà le rôle {role.mention} !"
        ))

    # Message de progression
    progress = await ctx.send(embed=discord.Embed(
        title="⏳ Attribution en cours...",
        description=(
            f"Rôle : {role.mention}\n"
            f"Cible : **{cible}** — **{len(targets)}** membre(s) à traiter\n\n"
            f"`0 / {len(targets)}` ████░░░░░░ 0%"
        ),
        color=0x5865F2
    ))

    success = failed = 0
    for i, member in enumerate(targets, 1):
        try:
            await member.add_roles(role, reason=f"[CL] Demandé par {ctx.author}")
            success += 1
        except Exception:
            failed += 1

        # Mise à jour de la barre de progression toutes les 10 membres
        if i % 10 == 0 or i == len(targets):
            pct   = int(i / len(targets) * 100)
            filled = int(pct / 10)
            bar   = "█" * filled + "░" * (10 - filled)
            await progress.edit(embed=discord.Embed(
                title="⏳ Attribution en cours...",
                description=(
                    f"Rôle : {role.mention}\n"
                    f"Cible : **{cible}** — **{len(targets)}** membre(s)\n\n"
                    f"`{i} / {len(targets)}` {bar} {pct}%"
                ),
                color=0x5865F2
            ))

    # Résultat final
    color  = 0x57F289 if failed == 0 else 0xFEE75C
    emoji  = "✅" if failed == 0 else "⚠️"
    await progress.edit(embed=discord.Embed(
        title=f"{emoji} Attribution terminée",
        description=(
            f"Rôle : {role.mention}\n"
            f"✅ Succès : **{success}** membre(s)\n"
            + (f"❌ Échecs : **{failed}** membre(s)\n" if failed else "") +
            f"\nUtilise `+cl @role remove` pour retirer le rôle à tous."
        ),
        color=color,
        timestamp=datetime.now(timezone.utc)
    ))


@bot.command(name="clremove", aliases=["clr", "cl-remove"])
@commands.has_permissions(manage_roles=True)
@commands.bot_has_permissions(manage_roles=True)
async def cmd_cl_remove(ctx, role: discord.Role, cible: str = "everyone"):
    """Retire un rôle à tous les membres. +clremove @role [everyone|humans|bots]"""

    cible = cible.lower()
    all_members = [m for m in ctx.guild.members if not m.bot] if cible == "humans" \
        else [m for m in ctx.guild.members if m.bot] if cible == "bots" \
        else ctx.guild.members

    if role >= ctx.guild.me.top_role:
        return await ctx.send(embed=embed_error(
            f"Je ne peux pas retirer {role.mention} car il est au-dessus de mon rôle."
        ))
    if role >= ctx.author.top_role and ctx.author != ctx.guild.owner:
        return await ctx.send(embed=embed_error(
            f"Tu ne peux pas retirer {role.mention} car il est au-dessus de ton rôle."
        ))

    targets = [m for m in all_members if role in m.roles]

    if not targets:
        return await ctx.send(embed=embed_success(
            f"Aucun membre ciblé ne possède le rôle {role.mention}."
        ))

    progress = await ctx.send(embed=discord.Embed(
        title="⏳ Retrait en cours...",
        description=(
            f"Rôle : {role.mention}\n"
            f"Cible : **{cible}** — **{len(targets)}** membre(s) à traiter\n\n"
            f"`0 / {len(targets)}` ████░░░░░░ 0%"
        ),
        color=0xED4245
    ))

    success = failed = 0
    for i, member in enumerate(targets, 1):
        try:
            await member.remove_roles(role, reason=f"[CLR] Demandé par {ctx.author}")
            success += 1
        except Exception:
            failed += 1

        if i % 10 == 0 or i == len(targets):
            pct   = int(i / len(targets) * 100)
            filled = int(pct / 10)
            bar   = "█" * filled + "░" * (10 - filled)
            await progress.edit(embed=discord.Embed(
                title="⏳ Retrait en cours...",
                description=(
                    f"Rôle : {role.mention}\n"
                    f"Cible : **{cible}** — **{len(targets)}** membre(s)\n\n"
                    f"`{i} / {len(targets)}` {bar} {pct}%"
                ),
                color=0xED4245
            ))

    color  = 0x57F289 if failed == 0 else 0xFEE75C
    emoji  = "✅" if failed == 0 else "⚠️"
    await progress.edit(embed=discord.Embed(
        title=f"{emoji} Retrait terminé",
        description=(
            f"Rôle : {role.mention}\n"
            f"✅ Succès : **{success}** membre(s)\n"
            + (f"❌ Échecs : **{failed}** membre(s)\n" if failed else "")
        ),
        color=color,
        timestamp=datetime.now(timezone.utc)
    ))


@bot.group(name="giveaway", aliases=["gw", "giveway"], invoke_without_command=True)
@commands.has_permissions(manage_guild=True)
async def cmd_giveaway(ctx):
    """Système de giveaway. Sous-commandes : start, end, reroll, list, cancel"""
    e = discord.Embed(
        title="🎉  Système de Giveaway",
        color=0xF1C40F,
        timestamp=datetime.now(timezone.utc)
    )
    e.add_field(
        name="⚙️ Commandes disponibles", inline=False,
        value=(
            "`.gw start <durée> <gagnants> <lot>` — Lancer un giveaway\n"
            "  *Durée : `10m`, `2h`, `1d`, `30s`*\n"
            "`.gw end <message_id>` — Terminer immédiatement\n"
            "`.gw reroll <message_id>` — Retirer au sort un nouveau gagnant\n"
            "`.gw cancel <message_id>` — Annuler sans tirage\n"
            "`.gw list` — Voir les giveaways actifs\n"
        )
    )
    e.add_field(
        name="📌 Exemple",
        value="`.gw start 24h 1 Nitro Discord`\n`.gw start 30m 3 Rôle VIP`",
        inline=False
    )
    await ctx.send(embed=e)


@cmd_giveaway.command(name="start", aliases=["create", "launch"])
@commands.has_permissions(manage_guild=True)
async def cmd_gw_start(ctx, duration: str, winners: str, *, prize: str):
    """Lance un giveaway. .gw start <durée> <nb_gagnants> <lot>
    Exemples : .gw start 1h 1 Nitro   |   .gw start 30m 3 Rôle VIP"""

    # Validation nb gagnants
    try:
        winners = int(winners)
    except ValueError:
        return await ctx.send(embed=embed_error(
            "Nombre de gagnants invalide. Exemple : `.gw start 1h 1 Nitro`"
        ))

    # Validation durée
    secs = _parse_duration(duration)
    if secs is None:
        return await ctx.send(embed=embed_error(
            "Durée invalide. Exemples : `30s`, `10m`, `2h`, `1d`"
        ))
    if secs < 10:
        return await ctx.send(embed=embed_error("Durée minimale : **10 secondes**."))
    if secs > 30 * 86400:
        return await ctx.send(embed=embed_error("Durée maximale : **30 jours**."))

    # Validation gagnants
    if winners < 1:
        return await ctx.send(embed=embed_error("Il faut au moins **1 gagnant**."))
    if winners > 10:
        return await ctx.send(embed=embed_error("Maximum **10 gagnants** par giveaway."))

    end_ts = _time.time() + secs
    data   = {
        "guild_id":      ctx.guild.id,
        "channel_id":    ctx.channel.id,
        "host_id":       ctx.author.id,
        "prize":         prize,
        "winners_count": winners,
        "end_time":      end_ts,
        "participants":  set(),
        "ended":         False,
        "winner_ids":    [],
    }

    # Envoi de l'embed + bouton
    try:
        await ctx.message.delete()
    except Exception:
        pass

    # Placeholder embed pour récupérer le message_id avant de créer la view
    placeholder = discord.Embed(title="⏳ Chargement du giveaway…", color=0xF1C40F)
    msg = await ctx.channel.send(embed=placeholder)

    giveaways[msg.id] = data
    _gw_save()

    view = GiveawayView(msg.id)
    await msg.edit(embed=_gw_embed(data, ctx.guild), view=view)

    if not giveaway_ticker.is_running():
        giveaway_ticker.start()


@cmd_giveaway.command(name="end")
@commands.has_permissions(manage_guild=True)
async def cmd_gw_end(ctx, message_id: int):
    """Termine immédiatement un giveaway."""
    data = giveaways.get(message_id)
    if not data:
        return await ctx.send(embed=embed_error(f"Aucun giveaway trouvé avec l'ID `{message_id}`."))
    if data["guild_id"] != ctx.guild.id:
        return await ctx.send(embed=embed_error("Ce giveaway n'appartient pas à ce serveur."))
    if data["ended"]:
        return await ctx.send(embed=embed_error("Ce giveaway est déjà terminé."))

    channel = ctx.guild.get_channel(data["channel_id"])
    if not channel:
        return await ctx.send(embed=embed_error("Salon introuvable."))

    await _end_giveaway(message_id, channel)
    await ctx.send(embed=embed_success(f"Giveaway **{data['prize']}** terminé !"), delete_after=5)


@cmd_giveaway.command(name="reroll")
@commands.has_permissions(manage_guild=True)
async def cmd_gw_reroll(ctx, message_id: int):
    """Tire au sort un nouveau gagnant pour un giveaway terminé."""
    data = giveaways.get(message_id)
    if not data:
        return await ctx.send(embed=embed_error(f"Aucun giveaway trouvé avec l'ID `{message_id}`."))
    if data["guild_id"] != ctx.guild.id:
        return await ctx.send(embed=embed_error("Ce giveaway n'appartient pas à ce serveur."))
    if not data["ended"]:
        return await ctx.send(embed=embed_error("Le giveaway n'est pas encore terminé. Utilise `.gw end <id>` d'abord."))

    participants = list(data["participants"])
    if not participants:
        return await ctx.send(embed=embed_error("Aucun participant, impossible de reroll."))

    new_winner = random.choice(participants)
    await ctx.send(
        f"🎊 **Reroll !** Le nouveau gagnant de **{data['prize']}** est <@{new_winner}> ! Félicitations !"
    )


@cmd_giveaway.command(name="cancel", aliases=["annuler"])
@commands.has_permissions(manage_guild=True)
async def cmd_gw_cancel(ctx, message_id: int):
    """Annule un giveaway sans tirer de gagnant."""
    data = giveaways.get(message_id)
    if not data:
        return await ctx.send(embed=embed_error(f"Aucun giveaway trouvé avec l'ID `{message_id}`."))
    if data["guild_id"] != ctx.guild.id:
        return await ctx.send(embed=embed_error("Ce giveaway n'appartient pas à ce serveur."))
    if data["ended"]:
        return await ctx.send(embed=embed_error("Ce giveaway est déjà terminé."))

    data["ended"]      = True
    data["winner_ids"] = []

    channel = ctx.guild.get_channel(data["channel_id"])
    if channel:
        try:
            msg = await channel.fetch_message(message_id)
            cancelled_embed = discord.Embed(
                title=f"❌ GIVEAWAY ANNULÉ — {data['prize']}",
                description=f"Ce giveaway a été annulé par {ctx.author.mention}.",
                color=0x95A5A6,
                timestamp=datetime.now(timezone.utc)
            )
            cancelled_embed.set_footer(text=f"{len(data['participants'])} participant(s)")
            view = discord.ui.View()
            btn  = discord.ui.Button(label="Annulé", style=discord.ButtonStyle.secondary,
                                     emoji="❌", disabled=True)
            view.add_item(btn)
            await msg.edit(embed=cancelled_embed, view=view)
        except Exception:
            pass

    del giveaways[message_id]
    _gw_save()
    await ctx.send(embed=embed_success(f"Giveaway **{data['prize']}** annulé."), delete_after=5)


@cmd_giveaway.command(name="list", aliases=["liste"])
@commands.has_permissions(manage_guild=True)
async def cmd_gw_list(ctx):
    """Liste tous les giveaways actifs du serveur."""
    actifs = [
        (mid, d) for mid, d in giveaways.items()
        if d["guild_id"] == ctx.guild.id and not d["ended"]
    ]
    termines = [
        (mid, d) for mid, d in giveaways.items()
        if d["guild_id"] == ctx.guild.id and d["ended"]
    ]

    e = discord.Embed(
        title="🎉  Giveaways du serveur",
        color=0xF1C40F,
        timestamp=datetime.now(timezone.utc)
    )

    if actifs:
        lines = []
        for mid, d in actifs:
            remaining = _format_remaining(d["end_time"] - _time.time())
            ch = ctx.guild.get_channel(d["channel_id"])
            ch_str = ch.mention if ch else "salon inconnu"
            lines.append(
                f"🎁 **{d['prize']}** — {len(d['participants'])} participants\n"
                f"  ↳ {d['winners_count']} gagnant(s) • Reste **{remaining}** • {ch_str} • ID `{mid}`"
            )
        e.add_field(name=f"✅ En cours ({len(actifs)})", value="\n".join(lines), inline=False)
    else:
        e.add_field(name="✅ En cours", value="Aucun giveaway actif.", inline=False)

    if termines:
        lines = []
        for mid, d in list(termines)[-5:]:   # 5 derniers
            if d["winner_ids"]:
                w_str = " ".join(f"<@{w}>" for w in d["winner_ids"])
            else:
                w_str = "Aucun gagnant"
            lines.append(f"🎊 **{d['prize']}** → {w_str} • ID `{mid}`")
        e.add_field(name=f"🏁 Terminés récemment", value="\n".join(lines), inline=False)

    await ctx.send(embed=e)


import time
import asyncio

async def _run_bot():
    """Lance le bot avec gestion des rate limits."""
    MAX_RETRIES = 10
    for attempt in range(MAX_RETRIES):
        try:
            async with bot:
                await bot.start(TOKEN)
            break
        except discord.errors.HTTPException as e:
            if e.status == 429:
                retry_after = getattr(e, 'retry_after', None)
                wait = float(retry_after) if retry_after else 60 * (attempt + 1)
                print(f"[RATE LIMIT] 429 détecté. Nouvelle tentative dans {wait:.0f}s... ({attempt+1}/{MAX_RETRIES})")
                await asyncio.sleep(wait)
            else:
                print(f"[HTTP ERROR] {e.status} : {e.text}")
                raise
        except (discord.errors.ConnectionClosed, discord.errors.GatewayNotFound) as e:
            wait = 10 * (attempt + 1)
            print(f"[CONNEXION] Déconnecté ({e}). Reconnexion dans {wait}s... ({attempt+1}/{MAX_RETRIES})")
            await asyncio.sleep(wait)
        except Exception as e:
            print(f"[ERREUR FATALE] {e}")
            raise
    else:
        print("[BOT] Nombre maximum de tentatives atteint. Arrêt.")

asyncio.run(_run_bot())