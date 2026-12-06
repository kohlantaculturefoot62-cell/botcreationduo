import os
import re
import time
import io
import zipfile
import itertools
import asyncio
import datetime
import random
import unicodedata
from zoneinfo import ZoneInfo
import uuid
import aiohttp
import discord
from discord import app_commands
from discord.ext import commands, tasks
from google import genai
import textwrap
import urllib.request
from difflib import SequenceMatcher
from PIL import Image, ImageDraw, ImageFont, ImageOps
import json

import glob
# ==========================================
# CONFIGURATION & ENVIRONNEMENT
# ==========================================

TOKEN = os.getenv("DISCORD_TOKEN")
GEMINI_KEY = os.getenv("GEMINI_API_KEY")

MODEL_NAME = "gemini-3.5-flash-lite"

# Salons & Catégories fixes
RECAP_CHANNEL_ID = 1545076756384579726            # 📰 Journal Stratégique Global
SALON_QUESTIONS_RECAP_ID = 1546598533333909728    # 🎙️ Fiches Questions & Conseil
SALON_BILAN_CANDIDATS_ID = 1549193526007435345    # 📊 Fiches Bilans Candidats
CATEGORY_TRIO_ID = 1541397070898921482
CATEGORY_QUATUOR_ID = 1541397227744927835
RESULTATS_CHANNEL_ID = 1545186500960985148
SALON_REMARQUES_QUESTIONS_ID = 1545503543405060178
SALON_BILAN_ORGAS_ID = 1549193526007435345        # 🛠️ Fiches Bilans Organisateurs (ou l'ID de ton choix)
# Salons Spectateurs
SALON_CHAT_SPECTATEURS_ID = 1544355721024635061
SALON_RECAP_SPECTATEURS_ID = 1546598600555888670
CATEGORY_EPREUVE_ID = 1547679122099277944  # ⚔️ Catégorie Épreuves
# Salons Annonces & Présentations Orgas
SALON_ANNONCES_TRAVAIL_ID = 1545823720676003890
SALON_ANNONCES_CANDIDATS_ID = 1537439670340681828
SALON_ARCHIVES_ANNONCES_ID = 1545823386700087456
SALON_PRESENTATION_ORGAS_ID = 1546603467580383332

MAX_CHANNELS_PER_CATEGORY = 45
ROLE_SPECTATEURS_NAME = "Spectateurs"
ROLE_ORGAS_NAME = "Orgas"
NOM_CATEGORIE_ARCHIVE = "📦 ARCHIVES DUOS"

# Mots-clés des catégories candidates à analyser
CATEGORIES_CIBLES = [
    "confessional",
    "confessionnal",
    "camps",
    "camp",
    "duo jaune",
    "duo rouge",
    "trio",
    "quatuor",
    "equipe rouge",
    "equipe jaune",
    "destin lies",
    "destins lies",
    "destin lie",
    "Alliés de l’ombre"
]

# Rôles génériques à ignorer pour trouver le rôle personnel du joueur
ROLES_GENERIQUES_A_IGNORER = [
    "arrivants",
    "everyone",
    "@everyone",
    "candidat",
    "candidats",
    "spectateur",
    "spectateurs",
    "orga",
    "orgas",
    "admin",
    "administrateur",
    "bot",
    "booster"
]

# Initialisation du client IA et du Bot Discord
gemini_client = genai.Client(api_key=GEMINI_KEY)

intents = discord.Intents.default()
intents.guilds = True
intents.message_content = True
intents.members = True
intents.voice_states = True

bot = commands.Bot(command_prefix="!", intents=intents)

# Variables globales en mémoire
DERNIERS_BINOMES_TIRES = []
ROLES_PERSO_EN_PAUSE = {}  # {member_id: role_id}
CHRONOS_EN_COURS = {}      # {key: start_datetime}
SESSIONS_RECHERCHE_ACTIVES = {}  # {channel_id: {"joueur": "...", "candidat_id": 123}}
# Suivi des minuteurs actifs : {channel_id: {"task": asyncio.Task, "start": datetime, "total_seconds": int}}
MINUTEURS_ACTIFS = {}
# Suivi du traducteur en direct : {channel_id: {"user_id": int, "nom": str}}
SESSIONS_DECODEUR = {}
CONFIG_EPREUVE_GLOBALE = {
    "questions": [],
    "temps_par_defaut": 15,
    "active": False
}

# Suivi de l'état d'épreuve par salon
ETATS_EPREUVES_SALONS = {}

# Suivi de la sélection d'équipes interactive (Draft)
ETAT_COMPOSITION = {
    "actif": False,
    "channel_id": None,
    "capitaine_1": None,
    "role_1": None,
    "capitaine_2": None,
    "role_2": None,
    "tour": 1
}

# Suivi de la planification quotidienne
DERNIER_JOUR_RECAP = None
DERNIER_JOUR_QUESTIONS = None

# ==========================================
# TÉLÉCHARGEMENT AUTOMATIQUE DES POLICES
# ==========================================
os.makedirs("fonts", exist_ok=True)
URLS_FONTS = {
    "fonts/Anton-Regular.ttf": "https://raw.githubusercontent.com/google/fonts/main/ofl/anton/Anton-Regular.ttf",
    "fonts/Roboto-Bold.ttf": "https://raw.githubusercontent.com/google/fonts/main/apache/roboto/Roboto-Bold.ttf",
    "fonts/Roboto-Regular.ttf": "https://raw.githubusercontent.com/google/fonts/main/apache/roboto/Roboto-Regular.ttf"
}
for path_font, url_font in URLS_FONTS.items():
    if not os.path.exists(path_font):
        try:
            urllib.request.urlretrieve(url_font, path_font)
        except Exception as e:
            print(f"⚠️ Police {path_font} non récupérée: {e}")

# ==========================================
# 0. FONCTIONS UTILITAIRES & SÉCURITÉ
# ==========================================

def est_orga_ou_admin(interaction: discord.Interaction) -> bool:
    """Vérifie si l'utilisateur est Administrateur ou possède le rôle Orgas."""
    if not interaction.guild:
        return False
    if interaction.user.guild_permissions.administrator:
        return True
    role_orga = discord.utils.get(interaction.guild.roles, name=ROLE_ORGAS_NAME)
    return (role_orga in interaction.user.roles) if role_orga else False


def nettoyer_texte(texte: str) -> str:
    """Retire les accents, les émojis, la ponctuation et met en minuscules."""
    if not texte:
        return ""
    texte_norm = unicodedata.normalize("NFD", texte)
    sans_accents = "".join(c for c in texte_norm if unicodedata.category(c) != "Mn")
    texte_min = sans_accents.lower()
    texte_propre = re.sub(r'[^a-z0-9\s]', '', texte_min)
    return re.sub(r'\s+', ' ', texte_propre).strip()


def formater_nom_salon(nom: str) -> str:
    """Nettoie et formate un pseudo ou nom de rôle pour un salon Discord."""
    nom_clean = nettoyer_texte(nom)
    return re.sub(r"[^a-z0-9_-]", "", nom_clean.replace(" ", "-"))


def est_categorie_candidate(category: discord.CategoryChannel) -> bool:
    """Vérifie si le nom de la catégorie (nettoyé) contient l'un des mots-clés."""
    if not category:
        return False
    cat_nom_propre = nettoyer_texte(category.name)
    return any(cible in cat_nom_propre for cible in CATEGORIES_CIBLES)


def get_spectateur_overwrites() -> discord.PermissionOverwrite:
    """Définit les droits stricts en lecture seule pour les Spectateurs (Textuel)."""
    return discord.PermissionOverwrite(
        view_channel=True,
        read_messages=True,
        read_message_history=True,
        send_messages=False,
        send_messages_in_threads=False,
        create_public_threads=False,
        create_private_threads=False,
        add_reactions=False,
        use_external_emojis=False,
        use_external_stickers=False,
        send_voice_messages=False
    )


def get_spectateur_voice_overwrites() -> discord.PermissionOverwrite:
    """Définit les droits stricts en écoute seule pour les Spectateurs (Vocal)."""
    return discord.PermissionOverwrite(
        view_channel=True,
        connect=True,
        speak=False,
        stream=False,
        use_voice_activation=False,
        use_soundboard=False,
        use_external_sounds=False,
        add_reactions=False
    )


def trouver_role_personnel(member: discord.Member, role_equipe: discord.Role = None) -> discord.Role:
    """Trouve le rôle spécifique/personnel du joueur (ex: @Ugo)."""
    nom_membre_clean = nettoyer_texte(member.display_name)
    pseudo_global_clean = nettoyer_texte(member.name)
    role_equipe_clean = nettoyer_texte(role_equipe.name) if role_equipe else ""

    for r in member.roles:
        if r.is_default():
            continue
        r_clean = nettoyer_texte(r.name)
        if r_clean in (nom_membre_clean, pseudo_global_clean):
            return r

    for r in member.roles:
        r_clean = nettoyer_texte(r.name)
        if r.is_default() or (role_equipe and r.id == role_equipe.id):
            continue
        if role_equipe and r_clean == role_equipe_clean:
            continue
        if r_clean in [nettoyer_texte(ign) for ign in ROLES_GENERIQUES_A_IGNORER]:
            continue
        return r

    return None


def decouper_texte_intelligent(texte: str, limite: int = 1900) -> list[str]:
    """Découpe un texte long sans jamais couper au milieu d'un mot ou d'une phrase."""
    if len(texte) <= limite:
        return [texte]

    morceaux = []
    texte_restant = texte.strip()

    while len(texte_restant) > limite:
        coupure = texte_restant.rfind("\n\n", 0, limite)
        if coupure == -1:
            coupure = texte_restant.rfind("\n", 0, limite)
        if coupure == -1:
            coupure = texte_restant.rfind(" ", 0, limite)
        if coupure == -1:
            coupure = limite

        morceau = texte_restant[:coupure].strip()
        if morceau:
            morceaux.append(morceau)

        texte_restant = texte_restant[coupure:].strip()

    if texte_restant:
        morceaux.append(texte_restant)

    return morceaux

# =======================================================
# 1. RÉSUMÉ DU SOIR & QUESTIONS CONFESSIONNAL ADAPTÉES
# =======================================================

async def poster_questions_automatiques(texte_recap: str):
    """Génère des questions d'interview courtes, précises et sans spoil pour les confessionnaux Discord."""
    salon_q = bot.get_channel(SALON_QUESTIONS_RECAP_ID)
    if not salon_q:
        print(f"❌ [ERREUR] Salon questions introuvable ({SALON_QUESTIONS_RECAP_ID})")
        return

    prompt_q = (
        "Tu es l'interviewer et showrunner d'un jeu de stratégie et de déduction communautaire joué SUR DISCORD.\n"
        "Voici le Journal Stratégique de la journée :\n\n"
        f"{texte_recap}\n\n"
        "Rédige une FICHE DE QUESTIONS DIRECTES ET COURTES pour l'équipe d'organisation (Staff/Orgas).\n\n"
        "RÈGLES D'OR ABSOLUES :\n"
        "1. CONTEXTE DISCORD : Le jeu se passe sur des salons, en vocal, en duos/trios et par messages. Oublie totalement les allusions à une île, au feu, aux cabanes ou à la survie physique.\n"
        "2. QUESTIONS COURTES ET IMPACTANTES : Maximum 1 à 2 phrases par question. Pose des questions directes, percutantes et fluides.\n"
        "3. NEUTRALITÉ ET ZÉRO SPOIL : Ne trahis aucun complot secret, aucune alliance cachée et ne donne aucun indice sur ce que les autres manigancent dans leur dos.\n"
        "4. MIROIR STRATÉGIQUE : Pousse le joueur à verbaliser sa lecture du jeu, sa confiance envers ses contacts et son positionnement pour les prochains votes.\n\n"
        "STRUCTURE ATTENDUE :\n\n"
        "## 🎙️ 1. QUESTIONS CONFESSIONNAL (INDIVIDUELLES)\n"
        "Sélectionne 3 à 4 candidats clés de la journée. Pour chacun :\n"
        "- **👤 [Nom du Candidat]**\n"
        "  - *Q1 :* [Question courte sur sa confiance ou son ressenti du moment sur le serveur]\n"
        "  - *Q2 :* [Question directe sur un dilemme, un choix de vote ou sa posture tactique]\n\n"
        "## ⚖️ 2. QUESTIONS CONSEIL / DÉBAT (GÉNÉRALES)\n"
        "- 3 questions ouvertes et courtes sur l'ambiance générale du serveur, la lisibilité des alliances ou la tension avant les votes (sans citer de noms).\n\n"
        "Renvoie UNIQUEMENT le texte formaté, prêt à l'emploi."
    )

    try:
        response = await asyncio.to_thread(
            gemini_client.models.generate_content,
            model=MODEL_NAME,
            contents=prompt_q
        )
        questions_texte = response.text.strip()
        
        paris_tz = ZoneInfo("Europe/Paris")
        date_str = datetime.datetime.now(paris_tz).strftime("%d/%m/%Y")

        header = f"🎙️ **SUGGESTIONS D'INTERVIEWS DISCORD & CONSEIL — {date_str}**\n*(Réservé aux Orgas • Zéro spoil)*\n\n"
        full_msg = header + questions_texte

        for chunk in decouper_texte_intelligent(full_msg, 1900):
            await salon_q.send(chunk)
            await asyncio.sleep(0.4)
        print(f"✅ Questions postées dans #{salon_q.name} ({salon_q.id})")

    except Exception as e:
        print(f"❌ Erreur génération questions neutres : {e}")


async def generer_et_envoyer_recap_quotidien(guild: discord.Guild, target_channel: discord.TextChannel):
    """Scanne les discussions du serveur et génère le Journal Stratégique adapté à Discord."""
    tz_paris = ZoneInfo("Europe/Paris")
    maintenant_paris = datetime.datetime.now(tz_paris)
    
    debut_journee_paris = maintenant_paris.replace(hour=0, minute=0, second=0, microsecond=0)
    debut_journee_utc = debut_journee_paris.astimezone(datetime.timezone.utc)

    # Contexte des récaps précédents (limité aux 2 derniers pour économiser les tokens)
    historique_recaps = []
    async for msg in target_channel.history(limit=8, oldest_first=False):
        if msg.author.id == bot.user.id and msg.content.strip():
            if not msg.content.startswith("📋") and not msg.content.startswith("🎙️"):
                historique_recaps.append(msg.content[:1200])
        if len(historique_recaps) >= 2:
            break

    historique_recaps.reverse()
    texte_contexte_passe = (
        "\n\n--- [RÉCAP PRÉCÉDENT] ---\n\n".join(historique_recaps)
        if historique_recaps
        else "Aucun récapitulatif antérieur (Début de l'aventure)."
    )

    salons_transcripts = []
    pieces_audio_gemini = []

    for channel in guild.text_channels:
        est_salon_log = (channel.name.lower() == "log-deplacements")
        
        if est_categorie_candidate(channel.category) or est_salon_log:
            if channel.name.startswith("🔒arch-"):
                continue

            lines = []
            async for msg in channel.history(after=debut_journee_utc, oldest_first=True):
                if msg.author.bot and not est_salon_log:
                    continue

                texte_msg = msg.content.strip()
                date_paris_msg = msg.created_at.astimezone(tz_paris)
                tag_heure = date_paris_msg.strftime('%H:%M')

                if msg.attachments:
                    for att in msg.attachments:
                        # 1. Fichiers texte
                        if att.filename.endswith(".txt"):
                            try:
                                file_bytes = await att.read()
                                texte_fichier = file_bytes.decode('utf-8')
                                texte_msg += f"\n[Fichier {att.filename}]: {texte_fichier[:1200]}"
                            except Exception as e:
                                print(f"Impossible de lire le fichier {att.filename} : {e}")

                        # 2. Notes vocales Discord / Fichiers audio
                        elif any(att.filename.lower().endswith(ext) for ext in [".ogg", ".mp3", ".wav", ".m4a"]):
                            try:
                                audio_bytes = await att.read()
                                mime = att.content_type or "audio/ogg"
                                tag_audio = f"[{tag_heure}] Note vocale de {msg.author.display_name} dans #{channel.name} :"
                                
                                pieces_audio_gemini.append(tag_audio)
                                pieces_audio_gemini.append(
                                    genai.types.Part.from_bytes(data=audio_bytes, mime_type=mime)
                                )
                                texte_msg += f" 🎙️ [Note vocale envoyée par {msg.author.display_name}]"
                            except Exception as e:
                                print(f"Impossible de charger la note vocale {att.filename} : {e}")

                if texte_msg.strip():
                    lines.append(f"[{tag_heure}] {msg.author.display_name}: {texte_msg.strip()}")

            if lines:
                cat_nom = channel.category.name if channel.category else "Sans Catégorie"
                salons_transcripts.append(
                    f"=== [{cat_nom.upper()}] #{channel.name} ({len(lines)} messages) ===\n" + "\n".join(lines)
                )

    if not salons_transcripts and not pieces_audio_gemini:
        await target_channel.send("😴 **Journal du jour :** Aucun échange sur le serveur aujourd'hui.")
        return

    full_context = "\n\n".join(salons_transcripts)
    date_str = maintenant_paris.strftime("%d/%m/%Y")

    prompt = (
        "Tu es l'analyste stratégique et showrunner d'un jeu de stratégie, d'alliances et d'éliminations joué SUR DISCORD.\n"
        f"JOURNÉE DU {date_str} (Heure de Paris).\n\n"
        "=== CONTEXTE RÉCENT (DERNIERS JOURS) ===\n"
        f"{texte_contexte_passe}\n\n"
        "=== DISCUSSIONS DE LA JOURNÉE SUR LES SALONS DISCORD ===\n"
        f"{full_context}\n\n"
        "NOTE IMPORTANTE SUR LES AUDIO : Plusieurs notes vocales réelles des candidats sont jointes en pièces jointes à cette requête. "
        "Écoute-les attentivement et intègre leurs propos, complots, aveux et hésitations dans le journal exactement comme les messages écrits.\n\n"
        "Rédige le **Journal de Bord Stratégique Global de la Journée** pour l'équipe d'organisation.\n"
        "Consignes de cadrage :\n"
        "1. CONTEXTE RÉEL : C'est un jeu sur serveur Discord. Parle de salons textuels, vocaux, discussions de camp, confessionnaux, logs et pactes. Zéro cliché d'île déserte, de sable ou de jungle.\n"
        "2. Sois précis sur les dynamiques entre joueurs, les trahisons, les hésitations et les cibles de vote.\n"
        "3. Structure avec ces sections obligatoires et des émojis :\n\n"
        "   - 🌍 **Ambiance Générale & Dynamique du Serveur**\n"
        "   - 🤝 **Pactes, Alliances & Négociations**\n"
        "   - 🎯 **Cibles Évoquées, Plans & Votes**\n"
        "   - ⚠️ **Double-Jeu, Secrets & Fuites d'Infos**\n"
        "   - 🎙️ **Points Clés des Confessionnaux & Salons Privés** (inclus l'analyse des notes vocales)\n"
        "   - 🗺️ **Mouvements & Logs Notables**\n"
        "   - 📌 **Synthèse par Salon Actif**\n"
        "   - 🕸️ **Cartographie des Liens** (Qui joue avec qui, les pivots, les joueurs isolés)\n"
        "   - 🏆 **Power Ranking Stratégique du Jour** :\n"
        "       🟢 *En position de force* (Bien entourés, maîtres du jeu, sous les radars)\n"
        "       🟡 *En équilibre* (Charnières, indécis, observateurs)\n"
        "       🔴 *En danger immédiat* (Cibles désignées, isolés, alliances percées)\n"
        "   - 🤡 **Le Bêtisier du Serveur (Moments Drôles & Perles)** : 3 à 5 punchlines, quiproquos, fails ou messages comiques sortis aujourd'hui.\n\n"
        "4. Reste analytique, percutant et direct."
    )

    payload_gemini = [prompt] + pieces_audio_gemini

    max_tentatives = 3
    for tentative in range(max_tentatives):
        try:
            response = await asyncio.to_thread(
                gemini_client.models.generate_content,
                model=MODEL_NAME,
                contents=payload_gemini
            )
            recap_text = response.text

            header = f"📰 **JOURNAL STRATÉGIQUE GLOBAL DU {date_str}**\n*(Réservé aux Orgas, Spectateurs et Admins • Écrit & Vocaux analysés)*\n\n"
            full_message = header + recap_text

            for chunk in decouper_texte_intelligent(full_message, 1900):
                await target_channel.send(chunk)
                await asyncio.sleep(0.4)
            
            print(f"✅ Journal posté dans #{target_channel.name} ({target_channel.id})")
            
            await asyncio.sleep(4)
            await poster_questions_automatiques(recap_text)
            return

        except Exception as e:
            if "503" in str(e) and tentative < max_tentatives - 1:
                await asyncio.sleep(4)
            else:
                await target_channel.send(f"❌ Erreur lors de la génération du journal : {e}")
                return

# =======================================================
# 2. COMMANDE MANUELLE /questions_confessionnal
# =======================================================

async def generer_questions_confessionnal(target_recap_channel: discord.TextChannel, candidat_nom: str = None) -> str:
    """Génère des questions d'interview courtes et adaptées à Discord."""
    recap_messages = [
        msg.content async for msg in target_recap_channel.history(limit=4, oldest_first=False)
        if not msg.content.startswith("😴") and "JOURNAL STRATÉGIQUE" in msg.content
    ]

    if not recap_messages:
        return "⚠️ Aucun journal stratégique récent trouvé dans le salon dédié."

    dernier_recap = "\n---\n".join(reversed(recap_messages))

    consigne_cible = (
        f"Concentre-toi UNIQUEMENT sur le joueur **{candidat_nom}**." 
        if candidat_nom else 
        "Choisis 3 ou 4 joueurs clés ayant des décisions stratégiques ou des votes cruciaux à gérer."
    )

    prompt = (
        "Tu es l'interviewer officiel d'un jeu de stratégie sur Discord.\n"
        "Ton rôle est d'aider les orgas à préparer des interviews courtes et percutantes au confessionnal.\n\n"
        "RÈGLES D'INTERVIEW DISCORD :\n"
        "- Contexte 100% Discord : discussions de salons, duos, alliances, votes (zéro mention de survie/île/flambeaux).\n"
        "- Questions courtes, directes et incisives (1 à 2 phrases max).\n"
        "- Neutralité absolue : pas de jugement ni de spoil des actions des autres.\n\n"
        f"Derniers événements :\n{dernier_recap}\n\n"
        f"Consigne : {consigne_cible}\n\n"
        "Structure pour chaque candidat :\n"
        "👤 **Joueur : [Nom]**\n"
        "🎯 **Position actuelle :** [1 phrase courte résumant sa situation]\n"
        "❓ **Questions (2 à 3 max) :**\n"
        "  - [Question courte sur sa confiance et ses alliances]\n"
        "  - [Question courte sur son dilemme ou son vote à venir]\n"
        "💡 **Objectif orga :** [Ce qu'on cherche à lui faire exprimer]"
    )

    max_tentatives = 3
    for tentative in range(max_tentatives):
        try:
            response = await asyncio.to_thread(
                gemini_client.models.generate_content,
                model=MODEL_NAME,
                contents=prompt
            )
            return response.text
        except Exception as e:
            if "503" in str(e) and tentative < max_tentatives - 1:
                await asyncio.sleep(2)
            else:
                return f"❌ Erreur IA lors de la génération des questions : {e}"


# =======================================================
# 2. RÉSUMÉ SPECTATEURS (AVEC BÊTISIER DE LA TRIBUNE)
# =======================================================

async def traiter_resume_spectateurs(guild: discord.Guild):
    """Extrait le chat spectateurs et génère le résumé structuré avec son bêtisier."""
    chat_spec = guild.get_channel(SALON_CHAT_SPECTATEURS_ID)
    dest_spec = guild.get_channel(SALON_RECAP_SPECTATEURS_ID)

    if not chat_spec or not dest_spec:
        return False, f"Salon chat (`{SALON_CHAT_SPECTATEURS_ID}`) ou récap (`{SALON_RECAP_SPECTATEURS_ID}`) introuvable."

    paris_tz = ZoneInfo("Europe/Paris")
    maintenant_paris = datetime.datetime.now(paris_tz)
    debut_journee_paris = maintenant_paris.replace(hour=0, minute=0, second=0, microsecond=0)
    debut_journee_utc = debut_journee_paris.astimezone(datetime.timezone.utc)

    messages = []
    async for msg in chat_spec.history(limit=2500, after=debut_journee_utc, oldest_first=True):
        if not msg.author.bot and msg.content.strip():
            date_m = msg.created_at.astimezone(paris_tz)
            messages.append(f"[{date_m.strftime('%H:%M')}] [{msg.author.display_name}] : {msg.content.strip()}")

    if not messages:
        return False, "Aucun message envoyé par les spectateurs aujourd'hui."

    texte_brut = "\n".join(messages)

    prompt = (
        "Tu es l'observateur officiel d'un jeu de stratégie. Voici l'intégralité des discussions "
        f"du salon des spectateurs aujourd'hui ({maintenant_paris.strftime('%d/%m/%Y')}) :\n\n"
        f"{texte_brut[:25000]}\n\n"
        "Rédige un récapitulatif structuré STRICTEMENT en 3 parties distinctes :\n\n"
        "## 🍿 1. DISCUSSIONS HORS-SUJET & BRUITS DE COULOIR\n"
        "- Résume les débats inutiles, délires, blagues, mèmes et hors-sujets abordés.\n\n"
        "## 🧠 2. ANALYSES STRATÉGIQUES & AVIS PERTINENTS\n"
        "- Résume leurs théories lucides, observations sur les erreurs/masterclass des candidats et pronostics de votes.\n\n"
        "## 🤡 3. LE BÊTISIER DE LA TRIBUNE (PERLES & PUNCHLINES DU CHAT)\n"
        "- Relève 3 à 5 messages hilarants, réactions à chaud absurdes, clashs bon enfant ou punchlines mémorables postées par les spectateurs.\n\n"
        "Garde un ton synthétique, fluide et structuré."
    )

    try:
        response = await asyncio.to_thread(
            gemini_client.models.generate_content,
            model=MODEL_NAME,
            contents=prompt
        )
        rapport = response.text.strip()
    except Exception as e:
        return False, f"Erreur IA : {e}"

    date_str = maintenant_paris.strftime("%d/%m/%Y")
    await dest_spec.send(f"📊 **RÉSUMÉ DU CHAT SPECTATEURS — {date_str}**")
    for bloc in decouper_texte_intelligent(rapport, limite=1900):
        await dest_spec.send(bloc)
        await asyncio.sleep(0.3)

    return True, f"Résumé spectateurs envoyé dans {dest_spec.mention} !"


# =======================================================
# 3. INTERVIEWS DU CONFESSIONNAL (JOURNALISTE OBJECTIF)
# =======================================================

async def generer_questions_confessionnal(target_recap_channel: discord.TextChannel, candidat_nom: str = None) -> str:
    """Lit le dernier récapitulatif disponible et génère des questions d'interview neutres et objectives."""
    recap_messages = [
        msg.content async for msg in target_recap_channel.history(limit=6, oldest_first=False)
        if not msg.content.startswith("😴") and "JOURNAL STRATÉGIQUE" in msg.content
    ]

    if not recap_messages:
        return "⚠️ Aucun journal stratégique récent trouvé dans le salon dédié."

    dernier_recap = "\n---\n".join(reversed(recap_messages))

    consigne_cible = (
        f"Concentre-toi UNIQUEMENT sur le candidat **{candidat_nom}**." 
        if candidat_nom else 
        "Choisis librement 3 ou 4 candidats ayant des choix stratégiques majeurs à faire ou au cœur des dynamiques du jour."
    )

    prompt = (
        "Tu es le journaliste/interviewer professionnel et IMPARTIAL d'un jeu de stratégie et d'aventure télévisé (type Koh-Lanta / Survivor / Big Brother).\n"
        "Ton rôle est d'aider les organisateurs à préparer les entretiens individuels au confessionnal.\n\n"
        "RÈGLES D'OR DE L'INTERVIEW :\n"
        "- NEUTRALITÉ ABSOLUE : Tu ne juges jamais les actions (pas de morale, pas de reproches, pas d'expressions accusatrices).\n"
        "- OBJECTIVITÉ : Tu constates les faits et tu poses des questions ouvertes sur les choix, réflexions et dilemmes.\n"
        "- NON-DIVULGATION : Tu ne révèles jamais ce que les autres candidats font ou disent en secret.\n"
        "- POSTURE : L'organisation est un miroir neutre qui pousse le joueur à expliciter sa stratégie.\n\n"
        f"Voici le récapitulatif des derniers événements du jeu :\n\n{dernier_recap}\n\n"
        f"Consigne : {consigne_cible}\n\n"
        "Pour chaque candidat sélectionné, structure la fiche ainsi :\n"
        "👤 **Candidat : [Nom]**\n"
        "🎯 **Situation constatée** (résumé factuel de sa posture en 1 phrase)\n"
        "❓ **3 Questions ouvertes** (au tutoiement, ton calme et journalistique)\n"
        "💡 **Objectif de l'interview** (comprendre sa réflexion ou sa gestion du risque)"
    )

    max_tentatives = 3
    for tentative in range(max_tentatives):
        try:
            response = await asyncio.to_thread(
                gemini_client.models.generate_content,
                model=MODEL_NAME,
                contents=prompt
            )
            return response.text
        except Exception as e:
            if "503" in str(e) and tentative < max_tentatives - 1:
                await asyncio.sleep(2)
            else:
                return f"❌ Erreur IA lors de la génération des questions : {e}"

# ==========================================
# 4. HORLOGE AUTOMATIQUE (TOUT À 23H30 PARIS)
# ==========================================

@tasks.loop(minutes=1)
async def horloge_serveur():
    """Horloge serveur calée sur l'heure de Paris.
    - Lundi 20h00 : Dossier Conseil (Archives 7j + scan 24h en direct)
    - Tous les soirs 23h30 : Journal global, Spectateurs, Confessionnal
    """
    global DERNIER_JOUR_RECAP, DERNIER_LUNDI_CONSEIL
    
    try:
        paris_tz = ZoneInfo("Europe/Paris")
        maintenant = datetime.datetime.now(paris_tz)
        jour_actuel = maintenant.strftime("%Y-%m-%d")

        # ========================================================
        # 1. DOSSIER CONSEIL — LUNDI 20H00 PILE
        # ========================================================
        if maintenant.weekday() == 0:  # 0 = Lundi
            if maintenant.hour == 20 and maintenant.minute >= 0 and DERNIER_LUNDI_CONSEIL != jour_actuel:
                DERNIER_LUNDI_CONSEIL = jour_actuel
                print(f"⏰ [Lundi 20:00 Paris] Lancement automatique du préparatif de conseil...")
                try:
                    for guild in bot.guilds:
                        await executer_preparatif_conseil(guild=guild, nom_tribu="Tribu au Conseil")
                except Exception as e_conseil:
                    print(f"❌ Erreur lors du préparatif de conseil : {e_conseil}")

        # ========================================================
        # 2. SESSION DU SOIR — TOUS LES SOIRS À 23H30 PILE
        # ========================================================
        if maintenant.hour == 23 and maintenant.minute >= 30 and DERNIER_JOUR_RECAP != jour_actuel:
            DERNIER_JOUR_RECAP = jour_actuel
            print(f"⏰ [23:30 Paris] Lancement automatique de la session du {jour_actuel}...")

            for guild in bot.guilds:
                salon_recap = bot.get_channel(RECAP_CHANNEL_ID)
                salon_questions = bot.get_channel(SALON_QUESTIONS_RECAP_ID)

                # 1. 📰 Journal Stratégique Global
                if salon_recap:
                    try:
                        print("📰 Génération du Journal Stratégique Global...")
                        await generer_et_envoyer_recap_quotidien(guild, salon_recap)
                    except Exception as e_recap:
                        print(f"❌ Erreur lors du journal quotidien : {e_recap}")
                else:
                    print(f"❌ Salon RECAP_CHANNEL_ID ({RECAP_CHANNEL_ID}) introuvable !")

                await asyncio.sleep(4)

                # 2. 🍿 Récapitulatif Spectateurs
                try:
                    print("🍿 Génération du Récapitulatif Spectateurs...")
                    succes_spec, msg_spec = await traiter_resume_spectateurs(guild)
                    if succes_spec:
                        print(f"✅ {msg_spec}")
                    else:
                        print(f"⚠️ Récap spectateurs : {msg_spec}")
                except Exception as e_spec:
                    print(f"❌ Erreur lors du récap spectateurs : {e_spec}")

                await asyncio.sleep(4)

                # 3. 🎙️ Questions Confessionnal / Interviews
                if salon_recap and salon_questions:
                    try:
                        print("🎙️ Génération des questions du confessionnal...")
                        questions_texte = await generer_questions_confessionnal(salon_recap)
                        date_str = maintenant.strftime("%d/%m/%Y")

                        embed_q = discord.Embed(
                            title=f"🎙️ SUGGESTIONS D'INTERVIEWS DISCORD — {date_str}",
                            description=questions_texte,
                            color=discord.Color.red()
                        )
                        embed_q.set_footer(text="Généré d'après le journal du jour • Réservé aux Orgas")

                        await salon_questions.send(embed=embed_q)
                        print("✅ Questions publiées !")
                    except Exception as e_q:
                        print(f"❌ Erreur lors de la génération des questions : {e_q}")
                else:
                    print("⚠️ Salon questions ou récap manquant pour les questions confessionnal.")

    except Exception as e_globale:
        print(f"❌ Erreur inattendue dans la boucle horloge_serveur : {e_globale}")


@horloge_serveur.error
async def horloge_serveur_error(error):
    """Filet de sécurité : Relance la tâche si elle plante de manière inattendue."""
    print(f"⚠️ Alerte : la tâche horloge s'est arrêtée : {error}")
    await asyncio.sleep(5)
    if not horloge_serveur.is_running():
        horloge_serveur.start()
        print("🔄 Tâche horloge redémarrée automatiquement.")
                
@bot.event
async def on_ready():
    await bot.tree.sync()
    nb_cmd = len(bot.tree.get_commands(type=discord.AppCommandType.chat_input))
    print(f"📊 Commandes slash : {nb_cmd}/100")
    if not horloge_serveur.is_running():
        horloge_serveur.start()
    print(f"🤖 Bot connecté en tant que : {bot.user}")
    print(f"⏰ Horloge active : Récapitulatif à 23h30 Paris | Questions à 09h00 Paris.")
    await relancer_boucles_indices_apres_crash(bot)
    await connexion_reprendre(bot)   # relance les épreuves Connexion interrompues par un redémarrage


@bot.event
async def on_voice_state_update(member: discord.Member, before: discord.VoiceState, after: discord.VoiceState):
    """Anti-triche vocal."""
    if member.bot:
        return

    if before.channel and not after.channel:
        print(f"⚠️ ALERTE TRICHE : {member.display_name} a QUITTÉ le salon vocal {before.channel.name} !")

    if not before.self_deaf and after.self_deaf:
        print(f"⚠️ ALERTE : {member.display_name} a COUPÉ SON CASQUE (Deafen).")

    if not before.self_mute and after.self_mute:
        print(f"⚠️ INFO : {member.display_name} s'est MUTÉ.")


@bot.tree.error
async def on_app_command_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    if isinstance(error, app_commands.CheckFailure):
        msg = "⛔ **Accès refusé :** Cette commande est strictement réservée aux membres ayant le rôle **Orgas** ou **Administrateur**."
        if interaction.response.is_done():
            await interaction.followup.send(msg, ephemeral=True)
        else:
            await interaction.response.send_message(msg, ephemeral=True)
    else:
        print(f"Erreur d'application Discord : {error}")


# ==========================================
# 5. GESTION DES DUOS & CANDIDATS
# ==========================================

@bot.tree.command(
    name="creer_duos", 
    description="Génère tous les salons duos possibles pour tous les membres possédant un rôle d'équipe."
)
@app_commands.describe(
    role_equipe="Le rôle de l'équipe à diviser en duos (ex: @Jaune ou @Rouge)",
    nom_categorie="Nom de la catégorie où créer les salons (ex: 🟡 DUOS JAUNE)"
)
@app_commands.check(est_orga_ou_admin)
async def creer_duos(interaction: discord.Interaction, role_equipe: discord.Role, nom_categorie: str):
    await interaction.response.defer(ephemeral=True)
    guild = interaction.guild

    membres = []
    async for member in guild.fetch_members(limit=None):
        if not member.bot and role_equipe in member.roles:
            membres.append(member)

    if len(membres) < 2:
        await interaction.followup.send(
            f"❌ Seulement {len(membres)} membre(s) trouvé(s) avec le rôle {role_equipe.mention} (minimum 2 requis).", 
            ephemeral=True
        )
        return

    candidats_data = []
    for m in membres:
        r_perso = trouver_role_personnel(m, role_equipe)
        candidats_data.append({
            "member": m,
            "role": r_perso,
            "display_name": m.display_name,
            "clean_name": formater_nom_salon(m.display_name)
        })

    role_spectateurs = discord.utils.get(guild.roles, name=ROLE_SPECTATEURS_NAME)
    role_orgas = discord.utils.get(guild.roles, name=ROLE_ORGAS_NAME)

    clean_target_name = nettoyer_texte(nom_categorie)
    existing_category = discord.utils.find(lambda c: nettoyer_texte(c.name) == clean_target_name, guild.categories)

    category_index = 1
    if existing_category:
        current_category = existing_category
        channel_count_in_current_cat = len(existing_category.channels)
    else:
        current_category = await guild.create_category(nom_categorie)
        channel_count_in_current_cat = 0

    duos = list(itertools.combinations(candidats_data, 2))
    total_duos = len(duos)

    await interaction.followup.send(
        f"⏳ Création de **{total_duos} salons duos** pour les **{len(membres)} membres** de {role_equipe.mention} dans **{nom_categorie}**...",
        ephemeral=True
    )

    for c1, c2 in duos:
        if channel_count_in_current_cat >= MAX_CHANNELS_PER_CATEGORY:
            category_index += 1
            current_category = await guild.create_category(f"{nom_categorie} - {category_index}")
            channel_count_in_current_cat = 0
            await asyncio.sleep(1)

        overwrites = {
            guild.default_role: discord.PermissionOverwrite(read_messages=False, view_channel=False),
            guild.me: discord.PermissionOverwrite(read_messages=True, view_channel=True, send_messages=True)
        }

        if c1["role"]:
            overwrites[c1["role"]] = discord.PermissionOverwrite(read_messages=True, view_channel=True, send_messages=True)

        if c2["role"]:
            overwrites[c2["role"]] = discord.PermissionOverwrite(read_messages=True, view_channel=True, send_messages=True)

        if role_spectateurs:
            overwrites[role_spectateurs] = get_spectateur_overwrites()

        if role_orgas:
            overwrites[role_orgas] = discord.PermissionOverwrite(
                read_messages=True, view_channel=True, read_message_history=True, send_messages=True
            )

        nom_salon = f"duo-{c1['clean_name']}-{c2['clean_name']}"
        await guild.create_text_channel(name=nom_salon, category=current_category, overwrites=overwrites)
        channel_count_in_current_cat += 1

        await asyncio.sleep(0.6)

    await interaction.followup.send(
        f"✅ **Terminé !** **{total_duos} salons duos** créés dans la catégorie **{current_category.name}**.", 
        ephemeral=True
    )


@bot.tree.command(
    name="eliminer_candidat", 
    description="Archive tous les salons duos d'un candidat éliminé et retire les accès des participants."
)
@app_commands.describe(role_candidat="Le rôle du candidat éliminé (ex: @Lucas)")
@app_commands.check(est_orga_ou_admin)
async def eliminer_candidat(interaction: discord.Interaction, role_candidat: discord.Role):
    await interaction.response.defer(ephemeral=True)
    guild = interaction.guild

    role_spectateurs = discord.utils.get(guild.roles, name=ROLE_SPECTATEURS_NAME)
    role_orgas = discord.utils.get(guild.roles, name=ROLE_ORGAS_NAME)

    targeted_channels = []
    for channel in guild.text_channels:
        if (channel.name.startswith("duo-") or channel.name.startswith("🔗・") or channel.name.startswith("🔺・")) and role_candidat in channel.overwrites:
            targeted_channels.append(channel)

    if not targeted_channels:
        await interaction.followup.send(f"ℹ️ Aucun salon actif trouvé pour le rôle {role_candidat.mention}.", ephemeral=True)
        return

    clean_arch_name = nettoyer_texte(NOM_CATEGORIE_ARCHIVE)
    archive_categories = [c for c in guild.categories if clean_arch_name in nettoyer_texte(c.name)]
    if archive_categories:
        current_archive_cat = archive_categories[-1]
    else:
        current_archive_cat = await guild.create_category(NOM_CATEGORIE_ARCHIVE)

    archived_count = 0
    cat_index = len(archive_categories) or 1

    for channel in targeted_channels:
        if len(current_archive_cat.channels) >= MAX_CHANNELS_PER_CATEGORY:
            cat_index += 1
            current_archive_cat = await guild.create_category(f"{NOM_CATEGORIE_ARCHIVE} - {cat_index}")
            await asyncio.sleep(1)

        new_overwrites = {
            guild.default_role: discord.PermissionOverwrite(read_messages=False, view_channel=False),
            guild.me: discord.PermissionOverwrite(read_messages=True, view_channel=True, send_messages=True)
        }

        if role_spectateurs:
            new_overwrites[role_spectateurs] = get_spectateur_overwrites()

        if role_orgas:
            new_overwrites[role_orgas] = discord.PermissionOverwrite(
                read_messages=True, view_channel=True, read_message_history=True, send_messages=False
            )

        nom_base = channel.name.replace("duo-", "").replace("🔗・", "").replace("🔺・", "").replace("🔶・", "")
        new_name = f"🔒arch-{nom_base}"
        await channel.edit(
            name=new_name,
            category=current_archive_cat,
            overwrites=new_overwrites,
            reason=f"Élimination du candidat {role_candidat.name}"
        )

        archived_count += 1
        await asyncio.sleep(0.6)

    await interaction.followup.send(
        f"🏆 **Élimination enregistrée :** {role_candidat.mention}\n"
        f"📦 **{archived_count} salons** ont été archivés dans **{current_archive_cat.name}**.\n"
        f"🔒 Les candidats n'ont plus accès à ces salons.",
        ephemeral=True
    )


# ========================================================
# 6. SALONS SPÉCIFIQUES (TRIOS, QUATUORS & VOCAUX)
# ========================================================

@bot.tree.command(
    name="creer_trio",
    description="Crée un salon trio privé dans la catégorie dédiée à partir des 3 rôles choisis."
)
@app_commands.describe(
    role_1="Rôle du premier candidat",
    role_2="Rôle du deuxième candidat",
    role_3="Rôle du troisième candidat"
)
@app_commands.check(est_orga_ou_admin)
async def creer_trio(
    interaction: discord.Interaction,
    role_1: discord.Role,
    role_2: discord.Role,
    role_3: discord.Role
):
    await interaction.response.defer(ephemeral=True)
    guild = interaction.guild

    categorie = guild.get_channel(CATEGORY_TRIO_ID)
    if not categorie or not isinstance(categorie, discord.CategoryChannel):
        await interaction.followup.send(f"❌ Catégorie Trio introuvable (ID: `{CATEGORY_TRIO_ID}`).", ephemeral=True)
        return

    roles_choisis = [role_1, role_2, role_3]
    if len(set(roles_choisis)) < 3:
        await interaction.followup.send("❌ Veuillez spécifier 3 rôles distincts.", ephemeral=True)
        return

    role_spectateurs = discord.utils.get(guild.roles, name=ROLE_SPECTATEURS_NAME)
    role_orgas = discord.utils.get(guild.roles, name=ROLE_ORGAS_NAME)

    overwrites = {
        guild.default_role: discord.PermissionOverwrite(read_messages=False, view_channel=False),
        guild.me: discord.PermissionOverwrite(read_messages=True, view_channel=True, send_messages=True)
    }

    for r in roles_choisis:
        overwrites[r] = discord.PermissionOverwrite(read_messages=True, view_channel=True, send_messages=True)

    if role_spectateurs:
        overwrites[role_spectateurs] = get_spectateur_overwrites()

    if role_orgas:
        overwrites[role_orgas] = discord.PermissionOverwrite(
            read_messages=True, view_channel=True, read_message_history=True, send_messages=True
        )

    noms = [formater_nom_salon(r.name) for r in roles_choisis]
    nom_salon = f"🔺・{'-'.join(noms)}"

    salon = await guild.create_text_channel(name=nom_salon, category=categorie, overwrites=overwrites)
    await interaction.followup.send(
        f"✅ **Trio créé :** {salon.mention} dans **{categorie.name}**\n"
        f"👥 Rôles autorisés : {role_1.mention}, {role_2.mention}, {role_3.mention}",
        ephemeral=True
    )


@bot.tree.command(
    name="creer_quatuor",
    description="Crée un salon quatuor privé dans la catégorie dédiée à partir des 4 rôles choisis."
)
@app_commands.describe(
    role_1="Rôle du premier candidat",
    role_2="Rôle du deuxième candidat",
    role_3="Rôle du troisième candidat",
    role_4="Rôle du quatrième candidat"
)
@app_commands.check(est_orga_ou_admin)
async def creer_quatuor(
    interaction: discord.Interaction,
    role_1: discord.Role,
    role_2: discord.Role,
    role_3: discord.Role,
    role_4: discord.Role
):
    await interaction.response.defer(ephemeral=True)
    guild = interaction.guild

    categorie = guild.get_channel(CATEGORY_QUATUOR_ID)
    if not categorie or not isinstance(categorie, discord.CategoryChannel):
        await interaction.followup.send(f"❌ Catégorie Quatuor introuvable (ID: `{CATEGORY_QUATUOR_ID}`).", ephemeral=True)
        return

    roles_choisis = [role_1, role_2, role_3, role_4]
    if len(set(roles_choisis)) < 4:
        await interaction.followup.send("❌ Veuillez spécifier 4 rôles distincts.", ephemeral=True)
        return

    role_spectateurs = discord.utils.get(guild.roles, name=ROLE_SPECTATEURS_NAME)
    role_orgas = discord.utils.get(guild.roles, name=ROLE_ORGAS_NAME)

    overwrites = {
        guild.default_role: discord.PermissionOverwrite(read_messages=False, view_channel=False),
        guild.me: discord.PermissionOverwrite(read_messages=True, view_channel=True, send_messages=True)
    }

    for r in roles_choisis:
        overwrites[r] = discord.PermissionOverwrite(read_messages=True, view_channel=True, send_messages=True)

    if role_spectateurs:
        overwrites[role_spectateurs] = get_spectateur_overwrites()

    if role_orgas:
        overwrites[role_orgas] = discord.PermissionOverwrite(
            read_messages=True, view_channel=True, read_message_history=True, send_messages=True
        )

    noms = [formater_nom_salon(r.name) for r in roles_choisis]
    nom_salon = f"🔶・{'-'.join(noms)}"

    salon = await guild.create_text_channel(name=nom_salon, category=categorie, overwrites=overwrites)
    await interaction.followup.send(
        f"✅ **Quatuor créé :** {salon.mention} dans **{categorie.name}**\n"
        f"👥 Rôles autorisés : {role_1.mention}, {role_2.mention}, {role_3.mention}, {role_4.mention}",
        ephemeral=True
    )


@bot.tree.command(
    name="creer_vocal",
    description="Crée un salon vocal privé pour 2 à 5 candidats (Spectateurs en écoute seule & Orgas inclus)."
)
@app_commands.describe(
    nom_categorie="Nom de la catégorie où placer le salon vocal",
    role_1="Premier candidat obligatoire",
    role_2="Deuxième candidat obligatoire",
    role_3="Troisième candidat optionnel",
    role_4="Quatrième candidat optionnel",
    role_5="Cinquième candidat optionnel"
)
@app_commands.check(est_orga_ou_admin)
async def creer_vocal(
    interaction: discord.Interaction,
    nom_categorie: str,
    role_1: discord.Role,
    role_2: discord.Role,
    role_3: discord.Role = None,
    role_4: discord.Role = None,
    role_5: discord.Role = None
):
    await interaction.response.defer(ephemeral=True)
    guild = interaction.guild

    target_clean = nettoyer_texte(nom_categorie)
    category = discord.utils.find(lambda c: nettoyer_texte(c.name) == target_clean, guild.categories)
    if not category:
        await interaction.followup.send(f"❌ Catégorie **{nom_categorie}** introuvable.", ephemeral=True)
        return

    roles_fournis = [r for r in [role_1, role_2, role_3, role_4, role_5] if r is not None]
    if len(set(roles_fournis)) < len(roles_fournis):
        await interaction.followup.send("❌ Veuillez ne pas sélectionner deux fois le même rôle.", ephemeral=True)
        return

    role_spectateurs = discord.utils.get(guild.roles, name=ROLE_SPECTATEURS_NAME)
    role_orgas = discord.utils.get(guild.roles, name=ROLE_ORGAS_NAME)

    overwrites = {
        guild.default_role: discord.PermissionOverwrite(view_channel=False, connect=False),
        guild.me: discord.PermissionOverwrite(view_channel=True, connect=True, speak=True, mute_members=True)
    }

    for r in roles_fournis:
        overwrites[r] = discord.PermissionOverwrite(
            view_channel=True,
            connect=True,
            speak=True,
            stream=True,
            use_voice_activation=True
        )

    if role_spectateurs:
        overwrites[role_spectateurs] = get_spectateur_voice_overwrites()

    if role_orgas:
        overwrites[role_orgas] = discord.PermissionOverwrite(
            view_channel=True,
            connect=True,
            speak=True,
            mute_members=True,
            deafen_members=True,
            move_members=True
        )

    noms = [formater_nom_salon(r.name) for r in roles_fournis]
    nom_vocal = f"🔊・{'-'.join(noms)}"

    salon_vocal = await guild.create_voice_channel(name=nom_vocal, category=category, overwrites=overwrites)
    
    mentions_roles = ", ".join([r.mention for r in roles_fournis])
    await interaction.followup.send(
        f"✅ **Salon vocal créé :** {salon_vocal.mention} dans **{category.name}**\n"
        f"👥 Candidats autorisés : {mentions_roles}\n"
        f"👁️ Spectateurs configurés en écoute seule.",
        ephemeral=True
    )


# ==========================================
# 7. SUPPRESSION & NETTOYAGE
# ==========================================

@bot.tree.command(name="supprimer_categorie", description="Supprime une catégorie entière et ses salons.")
@app_commands.describe(nom_categorie="Nom exact de la catégorie (ex: Duos Rouge - 1)")
@app_commands.check(est_orga_ou_admin)
async def supprimer_categorie(interaction: discord.Interaction, nom_categorie: str):
    await interaction.response.defer(ephemeral=True)
    guild = interaction.guild

    target_clean = nettoyer_texte(nom_categorie)
    category = discord.utils.find(lambda c: nettoyer_texte(c.name) == target_clean, guild.categories)
    if not category:
        await interaction.followup.send(f"❌ Catégorie **{nom_categorie}** introuvable.", ephemeral=True)
        return

    channels_to_delete = category.channels
    total_channels = len(channels_to_delete)

    for channel in channels_to_delete:
        try:
            await channel.delete(reason="Nettoyage")
            await asyncio.sleep(0.4)
        except Exception:
            pass

    await category.delete(reason="Nettoyage")
    await interaction.followup.send(f"🗑️ Catégorie **{nom_categorie}** et ses **{total_channels} salons** supprimés !", ephemeral=True)

@bot.tree.command(
    name="effacer_salon",
    description="Supprime tous les messages d'un salon (clone et recrée le salon à neuf avec les mêmes permissions)."
)
@app_commands.describe(salon="Optionnel : mentionnez le salon à vider (par défaut : le salon actuel)")
@app_commands.check(est_orga_ou_admin)
async def effacer_salon(interaction: discord.Interaction, salon: discord.TextChannel = None):
    await interaction.response.defer(ephemeral=True)
    target = salon or interaction.channel

    if not isinstance(target, discord.TextChannel):
        await interaction.followup.send("❌ Seuls les salons textuels peuvent être vidés.", ephemeral=True)
        return

    try:
        nouveau_salon = await target.clone(reason=f"Salon vidé par {interaction.user.display_name}")
        await target.delete(reason=f"Salon vidé par {interaction.user.display_name}")
        
        await nouveau_salon.send("🧹 **Le salon a été réinitialisé et vidé avec succès.**")
        if target.id != interaction.channel_id:
            await interaction.followup.send(f"✅ Le salon {nouveau_salon.mention} a été vidé.", ephemeral=True)
    except Exception as e:
        await interaction.followup.send(f"❌ Erreur lors de la réinitialisation : {e}", ephemeral=True)


@bot.tree.command(
    name="vider_categorie",
    description="Supprime tous les salons (textuels et vocaux) d'une catégorie tout en conservant la catégorie vide."
)
@app_commands.describe(nom_categorie="Nom de la catégorie dont vous souhaitez supprimer les salons")
@app_commands.check(est_orga_ou_admin)
async def vider_categorie(interaction: discord.Interaction, nom_categorie: str):
    await interaction.response.defer(ephemeral=True)
    guild = interaction.guild

    target_clean = nettoyer_texte(nom_categorie)
    category = discord.utils.find(lambda c: nettoyer_texte(c.name) == target_clean, guild.categories)
    
    if not category:
        await interaction.followup.send(f"❌ Catégorie **{nom_categorie}** introuvable.", ephemeral=True)
        return

    # Récupère tous les salons enfants (textuels, vocaux, stage, forum)
    salons_a_supprimer = list(category.channels)
    total_salons = len(salons_a_supprimer)

    if total_salons == 0:
        await interaction.followup.send(f"ℹ️ La catégorie **{category.name}** est déjà vide.", ephemeral=True)
        return

    nb_supprimes = 0
    for channel in salons_a_supprimer:
        try:
            await channel.delete(reason=f"Vidage de catégorie par {interaction.user.display_name}")
            nb_supprimes += 1
            await asyncio.sleep(0.4)
        except Exception as e:
            print(f"Erreur lors de la suppression de {channel.name} : {e}")

    await interaction.followup.send(
        f"🧹 **{nb_supprimes}/{total_salons} salon(s)** (textuels & vocaux) supprimé(s) dans la catégorie **{category.name}** (la catégorie a été conservée).",
        ephemeral=True
    )

# ========================================================
# 8. PERMISSIONS SPECTATEURS (SÉCURISÉES ANTI-RATE LIMIT)
# ========================================================

@bot.tree.command(
    name="ajouter_spectateurs_salon",
    description="Donne l'accès Spectateurs strict (lecture seule, zéro émoji/réaction) à un salon précis."
)
@app_commands.describe(salon="Optionnel : mentionnez le salon à configurer (par défaut : le salon actuel)")
@app_commands.check(est_orga_ou_admin)
async def ajouter_spectateurs_salon(interaction: discord.Interaction, salon: discord.TextChannel = None):
    await interaction.response.defer(ephemeral=True)
    guild = interaction.guild
    target_channel = salon or interaction.channel

    if not isinstance(target_channel, discord.TextChannel):
        await interaction.followup.send("❌ Cette commande ne s'applique qu'aux salons textuels.", ephemeral=True)
        return

    role_spectateurs = discord.utils.get(guild.roles, name=ROLE_SPECTATEURS_NAME)
    if not role_spectateurs:
        await interaction.followup.send(f"❌ Rôle **{ROLE_SPECTATEURS_NAME}** introuvable sur le serveur.", ephemeral=True)
        return

    overwrites = get_spectateur_overwrites()
    
    try:
        await target_channel.set_permissions(
            role_spectateurs, 
            overwrite=overwrites, 
            reason=f"Accès spectateur ajouté par {interaction.user.display_name}"
        )
        await interaction.followup.send(
            f"👁️ Accès **Spectateurs** appliqué au salon {target_channel.mention} !",
            ephemeral=True
        )
    except discord.HTTPException as e:
        if e.status == 429:
            await interaction.followup.send(
                "⏳ **Discord est temporairement surchargé (Rate Limit).** Réessaye dans 2 minutes.",
                ephemeral=True
            )
        else:
            await interaction.followup.send(f"❌ Erreur Discord : {e}", ephemeral=True)


# ==========================================
# 9. RÉSUMÉS IA & COMMANDES DE GESTION
# ==========================================

@bot.tree.command(
    name="resumer", 
    description="Génère un résumé IA (court ou détaillé) des derniers messages du salon."
)
@app_commands.describe(
    format="Choisissez entre un résumé synthétique/rapide ou une analyse complète",
    limite="Nombre de messages récents à analyser (par défaut: 100)"
)
@app_commands.choices(format=[
    app_commands.Choice(name="⚡ Résumé Court (Points clés rapides)", value="court"),
    app_commands.Choice(name="📖 Résumé Long (Analyse détaillée & stratégique)", value="long")
])
@app_commands.check(est_orga_ou_admin)
async def resumer(interaction: discord.Interaction, format: app_commands.Choice[str], limite: int = 100):
    await interaction.response.defer(ephemeral=True)
    channel = interaction.channel

    # 1. On va chercher les messages les plus récents (oldest_first=False)
    messages_bruts = [msg async for msg in channel.history(limit=limite, oldest_first=False)]
    
    # 2. On filtre les bots, messages vides et commandes
    user_messages = [
        msg for msg in messages_bruts 
        if not msg.author.bot 
        and msg.content.strip() 
        and not msg.content.startswith(("/", "!"))
    ]

    if len(user_messages) < 3:
        await interaction.followup.send("⚠️ Pas assez de messages récents pour générer un résumé pertinent.", ephemeral=True)
        return

    # 3. Remise en ordre chronologique pour l'analyse IA
    user_messages.reverse()

    transcript = "\n".join([f"{msg.author.display_name}: {msg.content}" for msg in user_messages])

    if format.value == "court":
        prompt = (
            "Tu es l'arbitre d'un jeu de stratégie. "
            f"Voici la transcription des messages récents du salon #{channel.name} :\n\n"
            f"{transcript}\n\n"
            "Fais un résumé **TRÈS COURT, CONCIS ET DIRECT** en 3 à 5 bullet points maximum :\n"
            "- 🎯 Sujet central en 1 phrase\n"
            "- 🤝 Décisions / Alliances évoquées\n"
            "- ⚠️ Orientations stratégiques ou cibles mentionnées\n"
            "- 🎭 Dynamique des échanges (Accord, Réserves, Négociation)"
        )
    else:
        prompt = (
            "Tu es l'analyste stratégique d'un jeu d'aventure/téléréalité. "
            f"Voici la transcription des messages récents échangés dans le salon #{channel.name} :\n\n"
            f"{transcript}\n\n"
            "Fais un **RÉSUMÉ DÉTAILLÉ ET STRUCTURÉ** en français, avec les sections suivantes :\n"
            "1. 🎯 **Analyse Thématique** (synthèse factuelle des sujets abordés)\n"
            "2. 🤝 **Accords & Propositions** (points de convergence ou de divergence)\n"
            "3. ⚠️ **Scénarios & Votes évoqués** (noms mentionnés, alternatives)\n"
            "4. 🎭 **Dynamique relationnelle** (postures observées)\n"
            "5. 💬 **Citations ou Moments Clés**"
        )

    max_tentatives = 3
    for tentative in range(max_tentatives):
        try:
            response = await asyncio.to_thread(
                gemini_client.models.generate_content,
                model=MODEL_NAME,
                contents=prompt
            )
            summary_text = response.text

            badge_titre = "⚡ Résumé Flash" if format.value == "court" else "📖 Résumé Détaillé"
            embed = discord.Embed(
                title=f"{badge_titre} — #{channel.name}",
                description=summary_text,
                color=discord.Color.gold() if format.value == "court" else discord.Color.purple()
            )
            embed.set_footer(text=f"Analyse basée sur les {len(user_messages)} derniers messages.")

            await interaction.followup.send(embed=embed, ephemeral=True)
            return

        except Exception as e:
            if "503" in str(e) and tentative < max_tentatives - 1:
                await asyncio.sleep(2)
            else:
                await interaction.followup.send(f"❌ Erreur IA après tentatives : {e}", ephemeral=True)
                return


@bot.tree.command(
    name="resumer_conv_orga", 
    description="Génère un résumé IA axé sur l'organisation et les décisions (pour le Staff)."
)
@app_commands.describe(
    format="Choisissez entre un résumé synthétique ou un compte-rendu complet",
    limite="Nombre de messages récents à analyser (par défaut: 100)"
)
@app_commands.choices(format=[
    app_commands.Choice(name="⚡ Résumé Court (Décisions & Actions rapides)", value="court"),
    app_commands.Choice(name="📖 Résumé Long (Compte-rendu détaillé)", value="long")
])
@app_commands.check(est_orga_ou_admin)
async def resumer_conv_orga(interaction: discord.Interaction, format: app_commands.Choice[str], limite: int = 100):
    await interaction.response.defer(ephemeral=True)
    channel = interaction.channel

    # 1. On récupère les VRAIS derniers messages (oldest_first=False)
    messages_bruts = [msg async for msg in channel.history(limit=limite, oldest_first=False)]

    # 2. Filtrer les bots, messages vides et commandes
    user_messages = [
        msg for msg in messages_bruts 
        if not msg.author.bot 
        and msg.content.strip() 
        and not msg.content.startswith(("/", "!"))
    ]

    if len(user_messages) < 3:
        await interaction.followup.send("⚠️ Pas assez de messages récents pour générer un compte-rendu pertinent.", ephemeral=True)
        return

    # 3. Remettre dans l'ordre chronologique pour que l'IA comprenne le fil de la discussion
    user_messages.reverse()

    transcript = "\n".join([f"{msg.author.display_name}: {msg.content}" for msg in user_messages])

    if format.value == "court":
        prompt = (
            "Tu es l'assistant de direction d'une équipe d'organisation d'un jeu.\n"
            f"Voici les {len(user_messages)} derniers messages échangés dans le salon #{channel.name} :\n\n"
            f"{transcript}\n\n"
            "Fais un résumé TRÈS COURT, CONCIS ET DIRECT en 3 à 5 bullet points maximum :\n"
            "- 🎯 Objectif/Sujet principal de la discussion\n"
            "- 🛠️ Décisions importantes actées\n"
            "- 📋 Actions à faire (Qui fait quoi ?)\n"
            "- 📅 Prochaines étapes"
        )
    else:
        prompt = (
            "Tu es l'assistant de direction d'une équipe d'organisation d'un jeu.\n"
            f"Voici les {len(user_messages)} derniers messages échangés dans le salon #{channel.name} :\n\n"
            f"{transcript}\n\n"
            "Rédige un COMPTE-RENDU DÉTAILLÉ ET PROFESSIONNEL en français avec ces sections :\n"
            "1. 🎯 **Sujets abordés**\n"
            "2. 🛠️ **Décisions prises** (validé / refusé)\n"
            "3. 📋 **Répartition des tâches** (qui fait quoi)\n"
            "4. 💡 **Idées & Propositions en attente**\n"
            "5. 📅 **Prochaines étapes & Deadlines**"
        )

    max_tentatives = 3
    for tentative in range(max_tentatives):
        try:
            response = await asyncio.to_thread(
                gemini_client.models.generate_content,
                model=MODEL_NAME,
                contents=prompt
            )
            summary_text = response.text

            badge_titre = "⚡ Compte-Rendu Flash" if format.value == "court" else "📖 Compte-Rendu Complet"
            embed = discord.Embed(
                title=f"{badge_titre} — #{channel.name}",
                description=summary_text,
                color=discord.Color.blue()
            )
            embed.set_footer(text=f"Analyse basée sur les {len(user_messages)} derniers messages.")

            await interaction.followup.send(embed=embed, ephemeral=True)
            return

        except Exception as e:
            if "503" in str(e) and tentative < max_tentatives - 1:
                await asyncio.sleep(2)
            else:
                await interaction.followup.send(f"❌ Erreur IA : {e}", ephemeral=True)
                return

@bot.tree.command(
    name="questions_confessionnal",
    description="Génère des questions journalistiques objectives pour les confessionnaux (sur-mesure ou global)."
)
@app_commands.describe(candidat="Optionnel : mentionnez le rôle d'un candidat précis (laisser vide pour les profils clés du jour)")
@app_commands.check(est_orga_ou_admin)
async def questions_confessionnal(interaction: discord.Interaction, candidat: discord.Role = None):
    await interaction.response.defer(ephemeral=True)

    source_recap_channel = bot.get_channel(RECAP_CHANNEL_ID) or interaction.channel
    candidat_nom = candidat.name if candidat else None

    resultat_text = await generer_questions_confessionnal(source_recap_channel, candidat_nom)

    titre = f"🎙️ Interview Confessionnal — {candidat.name}" if candidat else "🎙️ Suggestions Confessionnal du Jour"
    embed = discord.Embed(
        title=titre,
        description=resultat_text,
        color=discord.Color.red()
    )
    embed.set_footer(text="Généré par l'IA Journaliste • Réservé aux Orgas")

    await interaction.followup.send(embed=embed, ephemeral=True)


@bot.tree.command(
    name="forcer_recap_jour",
    description="Génère immédiatement le journal stratégique global dans le salon dédié."
)
@app_commands.check(est_orga_ou_admin)
async def forcer_recap_jour(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)

    target_channel = bot.get_channel(RECAP_CHANNEL_ID)
    if not target_channel:
        await interaction.followup.send(f"❌ Salon journal introuvable (ID: `{RECAP_CHANNEL_ID}`).", ephemeral=True)
        return

    await interaction.followup.send(f"⏳ Analyse des salons candidats en cours pour {target_channel.mention}...", ephemeral=True)
    await generer_et_envoyer_recap_quotidien(interaction.guild, target_channel)


@bot.tree.command(
    name="forcer_recap_spec",
    description="Force immédiatement la génération et l'envoi du récapitulatif du chat spectateurs."
)
@app_commands.check(est_orga_ou_admin)
async def forcer_recap_spec(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    succes, msg = await traiter_resume_spectateurs(interaction.guild)
    if succes:
        await interaction.followup.send(f"✅ {msg}", ephemeral=True)
    else:
        await interaction.followup.send(f"❌ {msg}", ephemeral=True)


@bot.tree.command(
    name="pause_taches",
    description="Met en pause l'envoi automatique du récap du soir et des questions du matin."
)
@app_commands.check(est_orga_ou_admin)
async def pause_taches(interaction: discord.Interaction):
    if horloge_serveur.is_running():
        horloge_serveur.stop()

    await interaction.response.send_message(
        "⏸️ **Tâches automatiques mises en pause :**\n- 🌙 Récap du soir (23h30 Paris) : **Arrêté**\n- 🎙️ Questions du matin (09h00 Paris) : **Arrêté**",
        ephemeral=True
    )


@bot.tree.command(
    name="reprendre_taches",
    description="Réactive l'envoi automatique du récap du soir et des questions du matin."
)
@app_commands.check(est_orga_ou_admin)
async def reprendre_taches(interaction: discord.Interaction):
    if not horloge_serveur.is_running():
        horloge_serveur.start()

    await interaction.response.send_message(
        "▶️ **Tâches automatiques réactivées :**\n- 🌙 Récap du soir (23h30 Paris) : **Actif**\n- 🎙️ Questions du matin (09h00 Paris) : **Actif**",
        ephemeral=True
    )


# ==========================================
# 10. ANIMATION DE TIRAGE AU SORT (BOULE NOIRE)
# ==========================================

@bot.tree.command(
    name="tirage_boules",
    description="Lance le tirage au sort des boules (blanches / noires) avec animation et suspense."
)
@app_commands.describe(
    participants="Mentionne les candidats participant au tirage (ex: @Sarah @Lucas @Maxime ...)",
    nombre_boules_noires="Nombre de boules noires dans le sac (par défaut : 1)",
    couleur_sauveur="Couleur des boules sécurisées (ex: Blanche ⚪, Rouge 🔴, Jaune 🟡)"
)
@app_commands.choices(couleur_sauveur=[
    app_commands.Choice(name="⚪ Boule Blanche (Classique)", value="⚪ Blanche"),
    app_commands.Choice(name="🔴 Boule Rouge (Équipe Rouge)", value="🔴 Rouge"),
    app_commands.Choice(name="🟡 Boule Jaune (Équipe Jaune)", value="🟡 Jaune")
])
@app_commands.check(est_orga_ou_admin)
async def tirage_boules(
    interaction: discord.Interaction, 
    participants: str, 
    nombre_boules_noires: int = 1,
    couleur_sauveur: app_commands.Choice[str] = None
):
    guild = interaction.guild
    channel = interaction.channel

    role_ids = [int(r.strip("<@&>")) for r in participants.split() if r.startswith("<@&") and r.endswith(">")]
    candidats = [guild.get_role(r_id) for r_id in role_ids if guild.get_role(r_id) is not None]

    if len(candidats) < 2:
        await interaction.response.send_message("❌ Mentionnez au moins 2 rôles de candidats pour le tirage.", ephemeral=True)
        return

    if nombre_boules_noires >= len(candidats) or nombre_boules_noires < 1:
        await interaction.response.send_message("❌ Le nombre de boules noires doit être compris entre 1 et le nombre de candidats - 1.", ephemeral=True)
        return

    await interaction.response.send_message("🏺 Lancement du tirage au sort dans le salon...", ephemeral=True)

    symbole_sauve = couleur_sauveur.value if couleur_sauveur else "⚪ Blanche"

    embed_intro = discord.Embed(
        title="🏺 LE TIRAGE DES BOULES",
        description=(
            f"**{len(candidats)} aventuriers** s'avancent vers le sac pour sceller leur destin.\n\n"
            f"📦 **Composition du sac :**\n"
            f"- {len(candidats) - nombre_boules_noires}x {symbole_sauve}\n"
            f"- {nombre_boules_noires}x ⚫ **Boule Noire**\n\n"
            "*(Chaque aventurier va plonger sa main dans le sac...)*"
        ),
        color=discord.Color.dark_grey()
    )
    embed_intro.set_footer(text="Le destin est en marche...")
    message_principal = await channel.send(embed=embed_intro)

    await asyncio.sleep(4)

    sac = (["⚫ Noire"] * nombre_boules_noires) + ([symbole_sauve] * (len(candidats) - nombre_boules_noires))
    random.shuffle(sac)

    ordre_passage = list(candidats)
    random.shuffle(ordre_passage)

    victimes_boule_noire = []
    texte_revelations = ""

    for i, candidat in enumerate(ordre_passage, 1):
        boule_tiree = sac.pop()

        if "Noire" in boule_tiree:
            victimes_boule_noire.append(candidat)
            symbole_affichage = "⚫ **BOULE NOIRE !**"
        else:
            symbole_affichage = f"{symbole_sauve} *(Sauf !)*"

        texte_revelations += f"**{i}.** {candidat.mention} plonge sa main dans le sac...\n➡️ Résultat : {symbole_affichage}\n\n"

        embed_update = discord.Embed(
            title="🏺 LE TIRAGE DES BOULES — EN COURS",
            description=texte_revelations,
            color=discord.Color.orange() if not victimes_boule_noire else discord.Color.red()
        )
        await message_principal.edit(embed=embed_update)
        await asyncio.sleep(3.5)

    mentions_victimes = ", ".join([v.mention for v in victimes_boule_noire])
    verdict_text = (
        f"{texte_revelations}"
        f"━━━━━━━━━━━━━━━━━━━━━━\n"
        f"☠️ **VERDICT DU DESTIN :**\n"
        f"{mentions_victimes} {'ont' if len(victimes_boule_noire) > 1 else 'a'} tiré la **Boule Noire** !"
    )

    embed_final = discord.Embed(
        title="🏺 LE TIRAGE DES BOULES — VERDICT FINAL",
        description=verdict_text,
        color=discord.Color.dark_red()
    )
    embed_final.set_footer(text="La sentence du tirage au sort est irrévocable.")
    await message_principal.edit(embed=embed_final)


# ========================================================
# 12. GESTION DU CONSEIL (ISOLATION & RESTAURATION)
# ========================================================

@bot.tree.command(
    name="activer_conseil",
    description="Isole une équipe pour le conseil : retire leurs rôles perso (accès camp & confessionnal uniquement)."
)
@app_commands.describe(role_equipe="L'équipe qui se rend au conseil (ex: @Jaune ou @Rouge)")
@app_commands.check(est_orga_ou_admin)
async def activer_conseil(interaction: discord.Interaction, role_equipe: discord.Role):
    global ROLES_PERSO_EN_PAUSE
    await interaction.response.defer(ephemeral=True)
    guild = interaction.guild

    membres_cibles = []
    async for member in guild.fetch_members(limit=None):
        if not member.bot and role_equipe.id in [r.id for r in member.roles]:
            membres_cibles.append(member)

    if not membres_cibles:
        await interaction.followup.send(f"❌ Aucun candidat trouvé avec le rôle {role_equipe.mention}.", ephemeral=True)
        return

    isoles = 0
    erreurs = []

    for m in membres_cibles:
        r_perso = trouver_role_personnel(m, role_equipe)
        if r_perso:
            if r_perso >= guild.me.top_role:
                erreurs.append(f"⚠️ Le rôle {r_perso.name} est plus haut que le rôle du bot !")
                continue
            
            try:
                await m.remove_roles(r_perso, reason=f"Activation du Conseil pour {role_equipe.name}")
                ROLES_PERSO_EN_PAUSE[m.id] = r_perso.id
                isoles += 1
                await asyncio.sleep(0.3)
            except Exception as e:
                erreurs.append(f"❌ {m.display_name} : {e}")
        else:
            erreurs.append(f"❓ Aucun rôle personnel détecté pour **{m.display_name}**")

    texte_reponse = (
        f"🔒 **Conseil Activé pour {role_equipe.mention} !**\n"
        f"- **{isoles}/{len(membres_cibles)} candidat(s)** ont perdu temporairement leur rôle personnel.\n"
        f"- Ils n'ont plus accès qu'à leur camp (`#discussion-generale`) et leur confessionnal.\n"
    )

    if erreurs:
        texte_reponse += "\n**Détails / Alertes :**\n" + "\n".join(erreurs[:5])

    await interaction.followup.send(texte_reponse, ephemeral=True)


@bot.tree.command(
    name="desactiver_conseil",
    description="Restaure les rôles personnels des candidats d'une équipe après le conseil."
)
@app_commands.describe(role_equipe="L'équipe qui revient du conseil (ex: @Jaune ou @Rouge)")
@app_commands.check(est_orga_ou_admin)
async def desactiver_conseil(interaction: discord.Interaction, role_equipe: discord.Role):
    global ROLES_PERSO_EN_PAUSE
    await interaction.response.defer(ephemeral=True)
    guild = interaction.guild

    restaures = 0
    async for member in guild.fetch_members(limit=None):
        if member.bot or role_equipe not in member.roles:
            continue

        role_a_rendre = None

        if member.id in ROLES_PERSO_EN_PAUSE:
            role_id = ROLES_PERSO_EN_PAUSE[member.id]
            role_a_rendre = guild.get_role(role_id)

        if not role_a_rendre:
            nom_clean = nettoyer_texte(member.display_name)
            for r in guild.roles:
                if nettoyer_texte(r.name) == nom_clean and not any(ign in r.name.lower() for ign in ROLES_GENERIQUES_A_IGNORER):
                    role_a_rendre = r
                    break

        if role_a_rendre and role_a_rendre not in member.roles:
            try:
                await member.add_roles(role_a_rendre, reason=f"Fin du Conseil pour {role_equipe.name}")
                restaures += 1
                if member.id in ROLES_PERSO_EN_PAUSE:
                    del ROLES_PERSO_EN_PAUSE[member.id]
                await asyncio.sleep(0.3)
            except Exception as e:
                print(f"Erreur lors de la remise du rôle à {member.display_name}: {e}")

    await interaction.followup.send(
        f"🔓 **Conseil Désactivé pour {role_equipe.mention} !**\n"
        f"- **{restaures} candidat(s)** ont récupéré leur rôle personnel.\n"
        f"- Leurs accès aux salons duos, binômes et discussions privées sont rouverts.",
        ephemeral=True
    )


@bot.tree.command(
    name="chrono_go",
    description="Lance le top départ d'une épreuve de recherche/fouille et démarre le chronomètre."
)
@app_commands.describe(
    cible="Le candidat ou l'équipe (ex: @Lucas ou @Jaune)",
    epreuve="Nom ou objectif de l'épreuve"
)
@app_commands.check(est_orga_ou_admin)
async def chrono_go(
    interaction: discord.Interaction,
    cible: discord.Role,
    epreuve: str = "Épreuve de recherche"
):
    channel = interaction.channel
    now = datetime.datetime.now(datetime.timezone.utc)
    
    cle = f"{channel.id}_{cible.id}"
    CHRONOS_EN_COURS[cle] = datetime.datetime.now()

    timestamp_actuel = int(now.timestamp())

    embed = discord.Embed(
        title="🟢 TOP DÉPART — CHRONOMÈTRE LANCÉ !",
        description=(
            f"🎯 **Épreuve :** {epreuve}\n"
            f"👤 **Candidat / Équipe :** {cible.mention}\n\n"
            f"⏱️ **Chronomètre en cours :** <t:{timestamp_actuel}:R>\n"
            f"*(L'orga utilisera `/chrono_stop` dès validation de la trouvaille)*"
        ),
        color=discord.Color.green()
    )
    embed.set_footer(text="Que le meilleur gagne !")
    await interaction.response.send_message(embed=embed)


@bot.tree.command(
    name="chrono_stop",
    description="Stoppe le chronomètre de l'épreuve et calcule le temps total exact."
)
@app_commands.describe(
    cible="Le candidat ou l'équipe concernée (ex: @Lucas ou @Jaune)"
)
@app_commands.check(est_orga_ou_admin)
async def chrono_stop(
    interaction: discord.Interaction,
    cible: discord.Role
):
    channel = interaction.channel
    cle = f"{channel.id}_{cible.id}"

    if cle not in CHRONOS_EN_COURS:
        await interaction.response.send_message(
            f"❌ Aucun chronomètre en cours pour {cible.mention} dans ce salon.",
            ephemeral=True
        )
        return

    debut = CHRONOS_EN_COURS.pop(cle)
    fin = datetime.datetime.now()
    duree_totale = (fin - debut).total_seconds()

    minutes = int(duree_totale // 60)
    secondes = round(duree_totale % 60, 2)

    if minutes > 0:
        temps_affiche = f"{minutes} min {secondes} s"
    else:
        temps_affiche = f"{secondes} secondes"

    embed = discord.Embed(
        title="🏁 FIN DE L'ÉPREUVE — TEMPS VALIDÉ !",
        description=(
            f"👤 **Candidat / Équipe :** {cible.mention}\n\n"
            f"⏱️ **Temps réalisé :** `{temps_affiche}`\n"
            f"*(Précision brute : {round(duree_totale, 2)}s)*"
        ),
        color=discord.Color.gold()
    )
    embed.set_footer(text="Performance enregistrée par les Orgas.")
    await interaction.response.send_message(embed=embed)


# ========================================================
# 14. QUIZ & ÉPREUVES AUTOMATISÉES (2 OPTIONS : EMBED OU TEXTE 5S)
# ========================================================

class GlobalQuizLancementView(discord.ui.View):
    def __init__(self, candidat: discord.Member, mode_affichage: str = "visuel"):
        super().__init__(timeout=1800)
        self.candidat = candidat
        self.mode_affichage = mode_affichage

    @discord.ui.button(label="🚀 DÉMARRER MON ÉPREUVE", style=discord.ButtonStyle.green, custom_id="btn_global_quiz_start")
    async def demarrer_quiz(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not CONFIG_EPREUVE_GLOBALE["active"]:
            await interaction.response.send_message("⛔ L'épreuve est actuellement clôturée ou non configurée.", ephemeral=True)
            return

        if interaction.user.id != self.candidat.id:
            await interaction.response.send_message("⛔ Seul le candidat concerné peut lancer son épreuve.", ephemeral=True)
            return

        button.disabled = True
        button.label = "⏳ ÉPREUVE EN COURS..."
        button.style = discord.ButtonStyle.grey
        await interaction.response.edit_message(view=self)

        channel = interaction.channel
        questions = CONFIG_EPREUVE_GLOBALE["questions"]

        if not questions:
            await channel.send("❌ Erreur : Aucune question chargée.")
            return

        ETATS_EPREUVES_SALONS[channel.id] = {
            "pause_demandee": False,
            "event": asyncio.Event()
        }
        ETATS_EPREUVES_SALONS[channel.id]["event"].set()

        msg_decompte = await channel.send("⚠️ **L'épreuve commence dans : 3**")
        for k in range(2, 0, -1):
            await asyncio.sleep(1)
            await msg_decompte.edit(content=f"⚠️ **L'épreuve commence dans : {k}**")
        await asyncio.sleep(1)
        await msg_decompte.delete()

        resultats = []

        for i, q in enumerate(questions, 1):
            if ETATS_EPREUVES_SALONS.get(channel.id, {}).get("pause_demandee"):
                msg_pause = await channel.send("⏸️ **ÉPREUVE EN PAUSE (Attente des Organisateurs)**")
                await ETATS_EPREUVES_SALONS[channel.id]["event"].wait()
                try:
                    await msg_pause.delete()
                except Exception:
                    pass

                msg_reprise = await channel.send("▶️ **Reprise dans 3 secondes...**")
                await asyncio.sleep(3)
                try:
                    await msg_reprise.delete()
                except Exception:
                    pass

            duree = int(q["secondes"])
            texte_q = q["question"]

            def check_reponse(m: discord.Message):
                return m.channel.id == channel.id and m.author.id == self.candidat.id

            debut_question = time.perf_counter()
            reponse_recue = False
            reponse_msg = None
            temps_pris = float(duree)

            # Option 1 : Mode visuel Embed
            if self.mode_affichage == "visuel":
                now = datetime.datetime.now(datetime.timezone.utc)
                fin_ts = int((now + datetime.timedelta(seconds=duree)).timestamp())

                embed_q = discord.Embed(
                    title=f"📋 QUESTION {i} / {len(questions)}",
                    description=(
                        f"# {texte_q}\n\n"
                        f"⏳ **Fin du chrono :** <t:{fin_ts}:R> *(Temps alloué : `{duree}s`)*"
                    ),
                    color=discord.Color.gold()
                )
                msg_principal = await channel.send(embed=embed_q)

                try:
                    reponse_msg = await bot.wait_for("message", timeout=duree, check=check_reponse)
                    temps_pris = round(time.perf_counter() - debut_question, 2)
                    reponse_recue = True

                    embed_rep = discord.Embed(
                        title=f"📋 QUESTION {i} / {len(questions)}",
                        description=f"# {texte_q}\n\n✅ **Réponse validée en `{temps_pris}s` !**",
                        color=discord.Color.green()
                    )
                    await msg_principal.edit(embed=embed_rep)
                except asyncio.TimeoutError:
                    embed_out = discord.Embed(
                        title=f"📋 QUESTION {i} / {len(questions)}",
                        description=f"# {texte_q}\n\n🛑 **TEMPS ÉCOULÉ !**",
                        color=discord.Color.dark_red()
                    )
                    await msg_principal.edit(embed=embed_out)

            # Option 2 : Mode secours texte pur décrémenté toutes les 5s
            else:
                msg_principal = await channel.send(f"# {texte_q}\n\n## ⏱️ Temps restant : **{duree}s**")
                tache_ecoute = asyncio.create_task(bot.wait_for("message", check=check_reponse))

                while not tache_ecoute.done():
                    ecoule = time.perf_counter() - debut_question
                    restant = max(0, int(duree - ecoule))

                    if restant <= 0:
                        break

                    try:
                        reponse_msg = await asyncio.wait_for(asyncio.shield(tache_ecoute), timeout=5.0)
                        reponse_recue = True
                        temps_pris = round(time.perf_counter() - debut_question, 2)
                        break
                    except asyncio.TimeoutError:
                        if not tache_ecoute.done():
                            sec_restantes = max(0, int(duree - (time.perf_counter() - debut_question)))
                            try:
                                await msg_principal.edit(content=f"# {texte_q}\n\n## ⏱️ Temps restant : **{sec_restantes}s**")
                            except Exception:
                                pass

                if not reponse_recue and not tache_ecoute.done():
                    tache_ecoute.cancel()

                if reponse_recue and reponse_msg:
                    try:
                        await msg_principal.edit(content=f"# {texte_q}\n\n## ✅ Répondu en **{temps_pris}s** !")
                    except Exception:
                        pass
                else:
                    try:
                        await msg_principal.edit(content=f"# {texte_q}\n\n## 🛑 TEMPS ÉCOULÉ !")
                    except Exception:
                        pass

            if reponse_recue and reponse_msg:
                resultats.append({
                    "index": i,
                    "question": texte_q,
                    "reponse": reponse_msg.content,
                    "temps": temps_pris,
                    "statut": "✅ Répondu"
                })
            else:
                resultats.append({
                    "index": i,
                    "question": texte_q,
                    "reponse": "*Aucune réponse*",
                    "temps": float(duree),
                    "statut": "❌ Hors délai"
                })

            await asyncio.sleep(2.0)
            try:
                await msg_principal.delete()
                if reponse_msg:
                    await reponse_msg.delete()
            except Exception:
                pass

            if i < len(questions) and not ETATS_EPREUVES_SALONS.get(channel.id, {}).get("pause_demandee"):
                msg_tampon = await channel.send(f"⏳ **Question suivante ({i + 1}/{len(questions)})...**")

                fin_sas = time.perf_counter() + 3.0
                while time.perf_counter() < fin_sas:
                    temps_attente = max(0.1, fin_sas - time.perf_counter())
                    try:
                        parasite = await bot.wait_for("message", timeout=temps_attente, check=check_reponse)
                        try:
                            await parasite.delete()
                        except Exception:
                            pass
                    except asyncio.TimeoutError:
                        break

                try:
                    await msg_tampon.delete()
                except Exception:
                    pass

        ETATS_EPREUVES_SALONS.pop(channel.id, None)

        temps_total_brut = round(sum(r["temps"] for r in resultats), 2)
        minutes = int(temps_total_brut // 60)
        sec_rest = round(temps_total_brut % 60, 2)
        temps_total_texte = f"{minutes} min {sec_rest} s" if minutes > 0 else f"{temps_total_brut} s"

        await channel.send(
            f"🏁 **ÉPREUVE TERMINÉE !**\n"
            f"Tes réponses ont bien été enregistrées.\n"
            f"⏱️ **Temps total cumulé :** `{temps_total_texte}`\n\nMerci !"
        )

        result_channel = bot.get_channel(RESULTATS_CHANNEL_ID)
        if result_channel:
            bonnes_reponses = sum(1 for r in resultats if r["statut"] == "✅ Répondu")

            lignes_recap = [
                f"⏱️ **TEMPS TOTAL CUMULÉ :** `{temps_total_texte}` *({temps_total_brut}s)*",
                f"🎯 **Taux de complétion :** `{bonnes_reponses}/{len(resultats)} dans les temps`\n",
                "━━━━━━━━━━━━━━━━━━━━━━\n"
            ]

            for r in resultats:
                lignes_recap.append(
                    f"**Q{r['index']}. {r['question']}**\n"
                    f"💬 `{r['reponse']}` ({r['statut']} en `{r['temps']}s`)\n"
                )

            recap_str = "\n".join(lignes_recap)

            embed_recap_orga = discord.Embed(
                title=f"📊 RÉSULTATS ÉPREUVE — {self.candidat.display_name}",
                description=recap_str if len(recap_str) <= 3900 else None,
                color=discord.Color.gold()
            )
            embed_recap_orga.set_footer(text=f"Temps total : {temps_total_texte} • ID : {self.candidat.id} • #{channel.name}")

            if len(recap_str) > 3900:
                await result_channel.send(f"📊 **RÉSULTATS DE L'ÉPREUVE — {self.candidat.mention}**")
                for chunk in [recap_str[j:j+1900] for j in range(0, len(recap_str), 1900)]:
                    await result_channel.send(chunk)
            else:
                await result_channel.send(embed=embed_recap_orga)


# ========================================================
# COMMANDES ORGAS ÉPREUVE
# ========================================================

@bot.tree.command(
    name="configurer_epreuve",
    description="Étape 1 : Charge et enregistre la banque de questions pour tous les candidats."
)
@app_commands.describe(
    salon_questions="Le salon secret où se trouvent les questions",
    temps_par_defaut="Temps par défaut en secondes si non spécifié (ex: 15)"
)
@app_commands.check(est_orga_ou_admin)
async def configurer_epreuve(
    interaction: discord.Interaction,
    salon_questions: discord.TextChannel,
    temps_par_defaut: int = 15
):
    await interaction.response.defer(ephemeral=True)
    global CONFIG_EPREUVE_GLOBALE

    questions = []
    async for msg in salon_questions.history(limit=25, oldest_first=False):
        if not msg.author.bot and msg.content.strip():
            for ligne in msg.content.strip().split("\n"):
                ligne = ligne.strip()
                if not ligne:
                    continue
                if "|" in ligne:
                    parties = ligne.split("|")
                    q_txt = parties[0].strip()
                    try:
                        t_sec = int(parties[1].strip())
                    except ValueError:
                        t_sec = temps_par_defaut
                else:
                    q_txt = ligne
                    t_sec = temps_par_defaut

                questions.append({"question": q_txt, "secondes": t_sec})
            if questions:
                break

    if not questions:
        await interaction.followup.send("❌ Aucune question valide trouvée dans le salon source.", ephemeral=True)
        return

    CONFIG_EPREUVE_GLOBALE["questions"] = questions
    CONFIG_EPREUVE_GLOBALE["temps_par_defaut"] = temps_par_defaut
    CONFIG_EPREUVE_GLOBALE["active"] = True

    await interaction.followup.send(
        f"✅ **Configuration enregistrée avec succès !**\n"
        f"- 📝 **{len(questions)} questions** chargées depuis {salon_questions.mention}.\n"
        f"- ⏱️ **Temps de base :** `{temps_par_defaut}s` par question.\n"
        f"- 📬 Les récaps seront envoyés sur <#{RESULTATS_CHANNEL_ID}>.\n\n"
        f"👉 *Lance maintenant `/lancer_epreuve`.*",
        ephemeral=True
    )


@bot.tree.command(
    name="lancer_epreuve",
    description="Étape 2 : Déploie l'épreuve pour un candidat précis (ou en masse sur une catégorie)."
)
@app_commands.describe(
    candidat="Optionnel : le candidat ciblé pour qui déployer l'épreuve",
    salon_cible="Optionnel : le salon où déployer (par défaut : salon actuel)",
    nom_categorie="Optionnel : nom de la catégorie pour déployer dans tous les confessionnaux en masse",
    mode_affichage="Mode visuel (Embed) ou Secours (Texte pur actualisé toutes les 5s)"
)
@app_commands.choices(mode_affichage=[
    app_commands.Choice(name="🎨 Visuel (Embed & Chrono dynamique standard)", value="visuel"),
    app_commands.Choice(name="⚡ Secours (Texte pur avec baisse de 5s en 5s)", value="secours")
])
@app_commands.check(est_orga_ou_admin)
async def lancer_epreuve(
    interaction: discord.Interaction,
    candidat: discord.Member = None,
    salon_cible: discord.TextChannel = None,
    nom_categorie: str = None,
    mode_affichage: app_commands.Choice[str] = None
):
    await interaction.response.defer(ephemeral=True)
    guild = interaction.guild

    mode_choisi = mode_affichage.value if mode_affichage else "visuel"

    if not CONFIG_EPREUVE_GLOBALE["active"] or not CONFIG_EPREUVE_GLOBALE["questions"]:
        await interaction.followup.send("❌ Aucune épreuve n'est configurée. Lance d'abord `/configurer_epreuve`.", ephemeral=True)
        return

    if candidat:
        target_ch = salon_cible or interaction.channel
        if not isinstance(target_ch, discord.TextChannel):
            await interaction.followup.send("❌ Le salon cible doit être un salon textuel.", ephemeral=True)
            return

        view = GlobalQuizLancementView(candidat=candidat, mode_affichage=mode_choisi)
        embed_invit = discord.Embed(
            title="🏺 ÉPREUVE DE RAPIDITÉ",
            description=(
                f"Bienvenue {candidat.mention} pour ton épreuve.\n\n"
                f"📌 **Consignes :**\n"
                f"- Les questions s'enchaînent automatiquement.\n"
                f"- Écris ta réponse directement ici.\n"
                f"- Les questions et réponses s'effaceront au fur et à mesure pour la confidentialité.\n\n"
                f"👉 **Clique sur le bouton vert ci-dessous dès que tu es prêt :**"
            ),
            color=discord.Color.dark_gold()
        )

        await target_ch.send(embed=embed_invit, view=view)
        await interaction.followup.send(
            f"🚀 **Épreuve déployée pour {candidat.mention}** dans {target_ch.mention} (Mode : `{mode_choisi}`) !",
            ephemeral=True
        )
        return

    if nom_categorie:
        cat_clean = nettoyer_texte(nom_categorie)
        category = discord.utils.find(lambda c: nettoyer_texte(c.name) == cat_clean, guild.categories)
        if not category:
            await interaction.followup.send(f"❌ Catégorie **{nom_categorie}** introuvable.", ephemeral=True)
            return

        salons_cibles = [ch for ch in category.channels if isinstance(ch, discord.TextChannel)]
        deplois = 0

        for ch in salons_cibles:
            candidat_trouve = None
            for cible, overwrite in ch.overwrites.items():
                if isinstance(cible, discord.Member) and not cible.bot:
                    candidat_trouve = cible
                    break
                elif isinstance(cible, discord.Role) and cible.name not in [ROLE_ORGAS_NAME, ROLE_SPECTATEURS_NAME, "@everyone"]:
                    for m in ch.guild.members:
                        if cible in m.roles and not m.bot:
                            candidat_trouve = m
                            break
                    if candidat_trouve:
                        break

            if not candidat_trouve:
                continue

            view = GlobalQuizLancementView(candidat=candidat_trouve, mode_affichage=mode_choisi)
            embed_invit = discord.Embed(
                title="🏺 ÉPREUVE DE RAPIDITÉ",
                description=(
                    f"Bienvenue {candidat_trouve.mention} pour ton épreuve.\n\n"
                    f"📌 **Consignes :**\n"
                    f"- Les questions s'enchaînent automatiquement.\n"
                    f"- Écris ta réponse directement ici.\n"
                    f"- Les questions et réponses s'effaceront au fur et à mesure pour la confidentialité.\n\n"
                    f"👉 **Clique sur le bouton vert ci-dessous dès que tu es prêt :**"
                ),
                color=discord.Color.dark_gold()
            )

            await ch.send(embed=embed_invit, view=view)
            deplois += 1
            await asyncio.sleep(0.4)

        await interaction.followup.send(
            f"🚀 **Épreuve déployée sur {deplois} salon(s)** de la catégorie **{category.name}** (Mode : `{mode_choisi}`) !",
            ephemeral=True
        )
        return

    await interaction.followup.send("❌ Veuillez renseigner un `candidat` ou un `nom_categorie`.", ephemeral=True)


@bot.tree.command(
    name="pause_epreuve",
    description="Met en pause l'épreuve : laisse finir la question en cours, puis bloque avant la suivante."
)
@app_commands.describe(salon="Optionnel : salon ciblé (par défaut : salon actuel)")
@app_commands.check(est_orga_ou_admin)
async def pause_epreuve(interaction: discord.Interaction, salon: discord.TextChannel = None):
    ch = salon or interaction.channel
    if ch.id not in ETATS_EPREUVES_SALONS:
        await interaction.response.send_message("❌ Aucune épreuve active trouvée dans ce salon.", ephemeral=True)
        return

    ETATS_EPREUVES_SALONS[ch.id]["pause_demandee"] = True
    ETATS_EPREUVES_SALONS[ch.id]["event"].clear()

    await interaction.response.send_message(
        f"⏸️ **Pause programmée dans {ch.mention} !**\n"
        f"Le candidat termine sa question actuelle, puis l'épreuve se mettra en pause avant la suivante.",
        ephemeral=True
    )


@bot.tree.command(
    name="reprendre_epreuve",
    description="Reprend une épreuve mise en pause dans un salon."
)
@app_commands.describe(salon="Optionnel : salon à relancer (par défaut : salon actuel)")
@app_commands.check(est_orga_ou_admin)
async def reprendre_epreuve(interaction: discord.Interaction, salon: discord.TextChannel = None):
    ch = salon or interaction.channel
    if ch.id not in ETATS_EPREUVES_SALONS or not ETATS_EPREUVES_SALONS[ch.id]["pause_demandee"]:
        await interaction.response.send_message("❌ L'épreuve n'est pas en attente de reprise dans ce salon.", ephemeral=True)
        return

    ETATS_EPREUVES_SALONS[ch.id]["pause_demandee"] = False
    ETATS_EPREUVES_SALONS[ch.id]["event"].set()

    await interaction.response.send_message(f"▶️ **Épreuve relancée avec succès dans {ch.mention} !**", ephemeral=True)


@bot.tree.command(
    name="terminer_epreuve",
    description="Étape 3 : Clôture définitivement l'épreuve en cours et réinitialise la configuration."
)
@app_commands.check(est_orga_ou_admin)
async def terminer_epreuve(interaction: discord.Interaction):
    global CONFIG_EPREUVE_GLOBALE
    CONFIG_EPREUVE_GLOBALE["active"] = False
    CONFIG_EPREUVE_GLOBALE["questions"] = []

    await interaction.response.send_message(
        "🛑 **Épreuve clôturée !**\n"
        "- Les boutons encore actifs ne peuvent plus lancer de questions.\n"
        "- La configuration en mémoire a été réinitialisée.",
        ephemeral=True
    )


# ========================================================
# 15. PRÉSENTATIONS (CANDIDATS & ORGAS AVEC PRÉNOM FORCÉ)
# ========================================================

async def analyser_candidat_ia(texte: str) -> dict:
    """Extrait le prénom et nettoie le texte via Gemini sans bloquer Discord."""
    if not texte:
        return {"nom": "Candidat", "texte": ""}

    prompt = (
        "Voici la présentation d'un participant à un jeu :\n\n"
        f"\"\"\"{texte}\"\"\"\n\n"
        "Consignes :\n"
        "1. Donne le prénom de la personne qui se présente (ex: Thomas, Simon, Sarah).\n"
        "2. Corrige les fautes d'orthographe et la ponctuation sans modifier le style.\n\n"
        "Format de réponse obligatoire :\n"
        "PRENOM: <prénom seul>\n"
        "TEXTE: <texte corrigé>"
    )

    try:
        response = await asyncio.to_thread(
            gemini_client.models.generate_content,
            model=MODEL_NAME,
            contents=prompt
        )
        rep = response.text.strip()

        prenom_match = re.search(r"PRENOM\s*:\s*\**([A-Za-zÀ-ÿ\-]+)\**", rep, re.IGNORECASE)
        prenom = prenom_match.group(1).capitalize() if prenom_match else ""

        texte_propre = texte.strip()
        if "TEXTE:" in rep:
            texte_propre = rep.split("TEXTE:", 1)[1].strip()

        if prenom:
            return {"nom": prenom, "texte": texte_propre}

    except Exception as e:
        print(f"Erreur lors de l'appel Gemini : {e}")

    lignes = [l.strip() for l in texte.split("\n") if l.strip()]
    premier_mot = lignes[0].split()[0].replace(":", "").capitalize() if lignes else "Candidat"
    return {"nom": premier_mot, "texte": texte.strip()}


def creer_embed_presentation_pure(prenom: str, texte: str, image_url: str = None) -> discord.Embed:
    """Génère la fiche officielle d'un aventurier."""
    embed = discord.Embed(
        title=f"🌴 {prenom.upper()}",
        description=texte,
        color=discord.Color.gold()
    )
    if image_url:
        embed.set_image(url=image_url)
    embed.set_footer(text=f"Aventurier : {prenom} • Fiche officielle")
    return embed


def creer_embed_presentation_orga(prenom: str, texte: str, image_url: str = None) -> discord.Embed:
    """Génère la fiche officielle d'un membre de l'organisation."""
    embed = discord.Embed(
        title=f"🛠️ {prenom.upper()} — ORGANISATION",
        description=texte,
        color=discord.Color.red()
    )
    if image_url:
        embed.set_image(url=image_url)
    embed.set_footer(text=f"Organisateur : {prenom} • Fiche Staff Officielle")
    return embed


@bot.tree.command(
    name="formater_presentation",
    description="Publie la présentation d'un message unique sous forme de fiche propre avec sa photo."
)
@app_commands.describe(
    message_id_ou_lien="L'ID du message ou son lien Discord",
    salon_destination="Optionnel : salon où envoyer l'embed (par défaut : salon actuel)"
)
@app_commands.check(est_orga_ou_admin)
async def formater_presentation(
    interaction: discord.Interaction,
    message_id_ou_lien: str,
    salon_destination: discord.TextChannel = None
):
    await interaction.response.defer(ephemeral=True)
    guild = interaction.guild
    dest_channel = salon_destination or interaction.channel

    msg_id = message_id_ou_lien.strip().split("/")[-1]
    try:
        msg_id_int = int(msg_id)
    except ValueError:
        await interaction.followup.send("❌ Lien ou ID de message invalide.", ephemeral=True)
        return

    source_msg = None
    try:
        source_msg = await interaction.channel.fetch_message(msg_id_int)
    except Exception:
        for ch in guild.text_channels:
            try:
                source_msg = await ch.fetch_message(msg_id_int)
                if source_msg:
                    break
            except Exception:
                continue

    if not source_msg:
        await interaction.followup.send("❌ Message introuvable sur le serveur.", ephemeral=True)
        return

    texte_brut = source_msg.content.strip()
    image_url = None
    if source_msg.attachments:
        for att in source_msg.attachments:
            if att.content_type and att.content_type.startswith("image/"):
                image_url = att.url
                break

    res_ia = await analyser_candidat_ia(texte_brut)
    embed = creer_embed_presentation_pure(
        prenom=res_ia["nom"],
        texte=res_ia["texte"],
        image_url=image_url
    )

    await dest_channel.send(embed=embed)
    await interaction.followup.send(f"✅ Fiche publiée dans {dest_channel.mention} !", ephemeral=True)


@bot.tree.command(
    name="formater_presentation_orga",
    description="Publie la fiche soignée d'un orga (détection automatique ou prénom forcé)."
)
@app_commands.describe(
    message_id_ou_lien="L'ID du message ou son lien Discord contenant la présentation de l'orga",
    prenom_force="Optionnel : forcer un prénom précis si l'IA risque de se tromper (ex: Sarah)",
    salon_destination="Optionnel : salon où envoyer l'embed (par défaut : salon orgas)"
)
@app_commands.check(est_orga_ou_admin)
async def formater_presentation_orga(
    interaction: discord.Interaction,
    message_id_ou_lien: str,
    prenom_force: str = None,
    salon_destination: discord.TextChannel = None
):
    await interaction.response.defer(ephemeral=True)
    guild = interaction.guild

    dest_channel = salon_destination or bot.get_channel(SALON_PRESENTATION_ORGAS_ID) or interaction.channel

    msg_id = message_id_ou_lien.strip().split("/")[-1]
    try:
        msg_id_int = int(msg_id)
    except ValueError:
        await interaction.followup.send("❌ Lien ou ID de message invalide.", ephemeral=True)
        return

    source_msg = None
    try:
        source_msg = await interaction.channel.fetch_message(msg_id_int)
    except Exception:
        for ch in guild.text_channels:
            try:
                source_msg = await ch.fetch_message(msg_id_int)
                if source_msg:
                    break
            except Exception:
                continue

    if not source_msg:
        await interaction.followup.send("❌ Message introuvable sur le serveur.", ephemeral=True)
        return

    texte_brut = source_msg.content.strip()
    image_url = None
    if source_msg.attachments:
        for att in source_msg.attachments:
            if att.content_type and att.content_type.startswith("image/"):
                image_url = att.url
                break

    res_ia = await analyser_candidat_ia(texte_brut)
    prenom_final = prenom_force.strip().capitalize() if prenom_force else res_ia["nom"]

    embed = creer_embed_presentation_orga(
        prenom=prenom_final,
        texte=res_ia["texte"],
        image_url=image_url
    )

    await dest_channel.send(embed=embed)
    await interaction.followup.send(
        f"✅ Fiche Orga de **{prenom_final}** publiée avec succès dans {dest_channel.mention} !",
        ephemeral=True
    )


@bot.tree.command(
    name="scanner_fil_presentations",
    description="Extrait le nombre demandé de présentations (Texte ➔ Photo) depuis un fil."
)
@app_commands.describe(
    salon_destination="Le salon où afficher les fiches finales (ex: #presentation)",
    nombre_candidats="Nombre exact de candidats à extraire (ex: 18)",
    fil="Optionnel : Le fil contenant les présentations (par défaut : fil actuel)"
)
@app_commands.check(est_orga_ou_admin)
async def scanner_fil_presentations(
    interaction: discord.Interaction,
    salon_destination: discord.TextChannel,
    nombre_candidats: int,
    fil: discord.Thread = None
):
    await interaction.response.defer(ephemeral=True)

    if nombre_candidats <= 0:
        await interaction.followup.send("❌ Le nombre de candidats doit être supérieur à 0.", ephemeral=True)
        return

    source_thread = fil
    if not source_thread:
        if isinstance(interaction.channel, discord.Thread):
            source_thread = interaction.channel
        else:
            await interaction.followup.send("❌ Exécute la commande dans le fil ou mentionne-le.", ephemeral=True)
            return

    raw_messages = [msg async for msg in source_thread.history(limit=250, oldest_first=True)]
    messages = [m for m in raw_messages if not m.author.bot and (m.content.strip() or m.attachments)]

    if not messages:
        await interaction.followup.send("❌ Aucun message trouvé dans ce fil.", ephemeral=True)
        return

    await interaction.followup.send(
        f"⏳ Extraction de **{nombre_candidats} candidats** depuis {source_thread.mention} vers {salon_destination.mention}...",
        ephemeral=True
    )

    paires = []
    i = 0
    total = len(messages)

    while i < total:
        msg = messages[i]
        texte = msg.content.strip()
        image_url = None

        if msg.attachments:
            for att in msg.attachments:
                if att.content_type and att.content_type.startswith("image/"):
                    image_url = att.url
                    break

        if texte and not image_url and (i + 1 < total):
            next_msg = messages[i + 1]
            if next_msg.attachments:
                for att in next_msg.attachments:
                    if att.content_type and att.content_type.startswith("image/"):
                        image_url = att.url
                        i += 1
                        break

        if texte:
            paires.append({"texte": texte, "image_url": image_url})

        if len(paires) >= nombre_candidats:
            break

        i += 1

    total_publies = 0
    for item in paires:
        res_ia = await analyser_candidat_ia(item["texte"])
        prenom = res_ia["nom"]
        texte_corrige = res_ia["texte"]

        embed = creer_embed_presentation_pure(
            prenom=prenom,
            texte=texte_corrige,
            image_url=item["image_url"]
        )

        await salon_destination.send(embed=embed)
        total_publies += 1
        await asyncio.sleep(2.0)

    await salon_destination.send(f"✨ **Les {total_publies} fiches d'aventuriers ont été publiées avec succès !**")
    await interaction.followup.send(
        f"✅ Terminé ! **{total_publies}/{nombre_candidats} fiches** publiées dans {salon_destination.mention}.",
        ephemeral=True
    )


@bot.tree.command(
    name="publier_derniere_presentation",
    description="Extrait et publie uniquement la toute dernière présentation postée dans le fil."
)
@app_commands.describe(
    salon_destination="Le salon où afficher la fiche (ex: #presentation)",
    fil="Optionnel : Le fil contenant la présentation (par défaut : fil actuel)"
)
@app_commands.check(est_orga_ou_admin)
async def publier_derniere_presentation(
    interaction: discord.Interaction,
    salon_destination: discord.TextChannel,
    fil: discord.Thread = None
):
    await interaction.response.defer(ephemeral=True)

    source_thread = fil or (interaction.channel if isinstance(interaction.channel, discord.Thread) else None)
    if not source_thread:
        await interaction.followup.send("❌ Exécute la commande dans le fil ou mentionne-le.", ephemeral=True)
        return

    raw_messages = [msg async for msg in source_thread.history(limit=15, oldest_first=False)]
    messages = [m for m in raw_messages if not m.author.bot and (m.content.strip() or m.attachments)]

    if not messages:
        await interaction.followup.send("❌ Aucun message récent trouvé dans ce fil.", ephemeral=True)
        return

    texte = None
    image_url = None

    for msg in messages:
        if not image_url and msg.attachments:
            for att in msg.attachments:
                if att.content_type and att.content_type.startswith("image/"):
                    image_url = att.url
                    break
        
        if not texte and msg.content.strip():
            texte = msg.content.strip()

        if texte:
            break

    if not texte:
        await interaction.followup.send("❌ Impossible de trouver un texte de présentation récent.", ephemeral=True)
        return

    res_ia = await analyser_candidat_ia(texte)
    prenom = res_ia["nom"]
    texte_corrige = res_ia["texte"]

    embed = creer_embed_presentation_pure(
        prenom=prenom,
        texte=texte_corrige,
        image_url=image_url
    )

    await salon_destination.send(embed=embed)
    await interaction.followup.send(
        f"✅ Dernière présentation publiée : **{prenom}** dans {salon_destination.mention} !",
        ephemeral=True
    )


# ========================================================
# 16. RELECTURE, REMPLACEMENT & ANALYSE D'AMBIGUÏTÉ
# ========================================================

async def traiter_et_analyser_questions_ia(lignes_brutes: list[str]) -> dict:
    """Corrige la formulation (format abécédaire inclus) et analyse les ambiguïtés."""
    texte_questions = "\n".join(lignes_brutes)

    prompt = (
        "Tu es l'arbitre en chef et concepteur d'épreuves de jeux télévisés (type Koh-Lanta / Survivor / Motus / Grand Concours).\n"
        "Voici une liste de questions brutes rédigées par des organisateurs pour une épreuve.\n"
        "NOTE IMPORTANTE : Il peut s'agir d'un Abécédaire (ex: 'A. Question dont la réponse commence par A', 'B - Question...', etc.) "
        "ou de questions avec un temps alloué à la fin (ex: '... | 15').\n\n"
        f"{texte_questions}\n\n"
        "MISSIONS :\n"
        "1. QUESTIONS_CORRIGEES : Réécris chaque question en corrigeant l'orthographe, la syntaxe et la ponctuation. "
        "Conserve IMPÉRATIVEMENT les lettres d'abécédaire (A, B, C...) et les timers éventuels (| 15) à la fin. Ne change jamais le fond ni la réponse attendue.\n"
        "2. ANALYSE_AMBIGUITE : Détecte les pièges, formulations floues, questions pouvant accepter plusieurs réponses valides non prévues, "
        "ou incohérences avec la lettre de l'abécédaire.\n\n"
        "Format STRICT attendu :\n"
        "===QUESTIONS===\n"
        "[Liste exacte des questions corrigées, une par ligne, sans numérotation ajoutée]\n"
        "===ANALYSE===\n"
        "[Remarques détaillées avec puces par question litigieuse, ou 'Aucune ambiguïté détectée. Questions claires.']"
    )

    try:
        response = await asyncio.to_thread(
            gemini_client.models.generate_content,
            model=MODEL_NAME,
            contents=prompt
        )
        rep = response.text.strip()

        questions_corrigees = []
        analyse_texte = "Aucune ambiguïté majeure détectée."

        if "===QUESTIONS===" in rep and "===ANALYSE===" in rep:
            parties = rep.split("===ANALYSE===")
            partie_q = parties[0].replace("===QUESTIONS===", "").strip()
            analyse_texte = parties[1].strip()
            questions_corrigees = [q.strip() for q in partie_q.split("\n") if q.strip()]
        else:
            questions_corrigees = [l.strip() for l in rep.split("\n") if l.strip()]

        return {
            "questions": questions_corrigees if questions_corrigees else lignes_brutes,
            "analyse": analyse_texte
        }

    except Exception as e:
        print(f"Erreur analyse questions Gemini : {e}")
        return {
            "questions": lignes_brutes,
            "analyse": f"⚠️ Erreur lors de l'analyse automatique : {e}"
        }


@bot.tree.command(
    name="corriger_salon_questions",
    description="Remplace le message brut par la version propre et envoie l'analyse des ambiguïtés aux orgas."
)
@app_commands.describe(
    salon_questions="Optionnel : Le salon où se trouvent les questions (par défaut : salon actuel)"
)
@app_commands.check(est_orga_ou_admin)
async def corriger_salon_questions(
    interaction: discord.Interaction,
    salon_questions: discord.TextChannel = None
):
    await interaction.response.defer(ephemeral=True)
    target_channel = salon_questions or interaction.channel

    message_cible = None
    async for msg in target_channel.history(limit=30, oldest_first=False):
        if not msg.author.bot and msg.content.strip():
            message_cible = msg
            break

    if not message_cible:
        await interaction.followup.send(f"❌ Aucun message trouvé dans {target_channel.mention}.", ephemeral=True)
        return

    lignes = [l.strip() for l in message_cible.content.strip().split("\n") if l.strip()]
    if not lignes:
        await interaction.followup.send("❌ Le message cible ne contient pas de texte valide.", ephemeral=True)
        return

    await interaction.followup.send(
        f"⏳ Traitement de **{len(lignes)} questions** (Correction + Audit d'ambiguïté)...",
        ephemeral=True
    )

    resultat = await traiter_et_analyser_questions_ia(lignes)
    questions_finales = resultat["questions"]
    texte_questions_clean = "\n".join(questions_finales)

    try:
        await message_cible.delete()
    except Exception as e:
        print(f"Impossible de supprimer le message original : {e}")

    await target_channel.send(texte_questions_clean)

    salon_remarques = bot.get_channel(SALON_REMARQUES_QUESTIONS_ID)
    if salon_remarques:
        embed_remarques = discord.Embed(
            title=f"🔎 AUDIT & AMBIGUÏTÉS — #{target_channel.name}",
            description=resultat["analyse"],
            color=discord.Color.orange()
        )
        embed_remarques.set_footer(text=f"Total : {len(questions_finales)} questions vérifiées.")

        if len(resultat["analyse"]) > 3900:
            await salon_remarques.send(f"🔎 **AUDIT DES QUESTIONS — #{target_channel.name}**")
            for chunk in [resultat["analyse"][i:i+1900] for i in range(0, len(resultat["analyse"]), 1900)]:
                await salon_remarques.send(chunk)
        else:
            await salon_remarques.send(embed=embed_remarques)

    await interaction.followup.send(
        f"✅ **Terminé !**\n"
        f"- Le message dans {target_channel.mention} a été remplacé par la version propre.\n"
        f"- Le rapport d'ambiguïté a été transmis sur <#{SALON_REMARQUES_QUESTIONS_ID}>.",
        ephemeral=True
    )


# ========================================================
# 17. GESTION DES ANNONCES (FORMATAGE & PUBLICATION)
# ========================================================

async def formater_annonce_ia(texte_brut: str) -> str:
    """Corrige l'orthographe, aère et optimise la mise en page Discord sans altérer le fond."""
    prompt = (
        "Tu es l'assistant de communication officiel d'un jeu d'aventure / téléréalité (type Koh-Lanta / Survivor).\n"
        "Voici le texte brut d'une annonce rédigée par l'organisation pour les candidats :\n\n"
        f"\"\"\"{texte_brut}\"\"\"\n\n"
        "CONSIGNES DE MISE EN PAGE DISCORD :\n"
        "1. Ne change JAMAIS les consignes, les règles, les horaires ou le sens du texte.\n"
        "2. Corrige les fautes d'orthographe, la grammaire et la ponctuation.\n"
        "3. Aère le texte de façon fluide et lisible pour mobile et PC (retours à la ligne, mise en gras **...** des éléments clés).\n"
        "4. Sois sobre sur les émojis : 1 à 2 émojis bien placés au total (ex: 📢, ⚠️, 🌴), pas de surcharge visuelle.\n"
        "5. Renvoie UNIQUEMENT le texte formaté prêt à être publié, sans aucune formule de politesse introductive."
    )

    try:
        response = await asyncio.to_thread(
            gemini_client.models.generate_content,
            model=MODEL_NAME,
            contents=prompt
        )
        return response.text.strip()
    except Exception as e:
        print(f"Erreur formatage annonce Gemini : {e}")
        return texte_brut.strip()


@bot.tree.command(
    name="formater_annonce",
    description="Met en page l'annonce dans le salon de travail avec bloc copiable."
)
@app_commands.describe(
    nombre_messages="Nombre de messages successifs du brouillon à fusionner (par défaut : 1)",
    salon_source="Optionnel : salon contenant le brouillon d'orga (par défaut : salon actuel)"
)
@app_commands.check(est_orga_ou_admin)
async def formater_annonce(
    interaction: discord.Interaction,
    nombre_messages: int = 1,
    salon_source: discord.TextChannel = None
):
    await interaction.response.defer(ephemeral=True)

    src_channel = salon_source or interaction.channel
    dest_channel = bot.get_channel(SALON_ANNONCES_TRAVAIL_ID)

    if not dest_channel:
        await interaction.followup.send(f"❌ Salon de travail introuvable (ID: `{SALON_ANNONCES_TRAVAIL_ID}`).", ephemeral=True)
        return

    raw_messages = [msg async for msg in src_channel.history(limit=nombre_messages * 3, oldest_first=False)]
    messages_valides = [m for m in raw_messages if not m.author.bot and m.content.strip()][:nombre_messages]

    if not messages_valides:
        await interaction.followup.send(f"❌ Aucun message trouvé dans {src_channel.mention}.", ephemeral=True)
        return

    messages_valides.reverse()
    texte_brut = "\n\n".join([m.content.strip() for m in messages_valides])

    texte_ameliore = await formater_annonce_ia(texte_brut)

    chunks = decouper_texte_intelligent(texte_ameliore, limite=1900)
    for bloc in chunks:
        await dest_channel.send(bloc)

    chunks_bruts = decouper_texte_intelligent(texte_ameliore, limite=1850)
    for i, chunk_b in enumerate(chunks_bruts, 1):
        suffixe = f" (Partie {i}/{len(chunks_bruts)})" if len(chunks_bruts) > 1 else ""
        await dest_channel.send(f"📋 **Texte brut à copier/coller{suffixe} :**\n```{chunk_b}```")

    await interaction.followup.send(
        f"✅ **Annonce mise en page et bloc copiable envoyés dans {dest_channel.mention} !**",
        ephemeral=True
    )


@bot.tree.command(
    name="publier_annonce",
    description="Publie l'annonce validée chez les candidats, l'archive et nettoie le salon de travail."
)
@app_commands.check(est_orga_ou_admin)
async def publier_annonce(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)

    source_channel = bot.get_channel(SALON_ANNONCES_TRAVAIL_ID)
    salon_candidats = bot.get_channel(SALON_ANNONCES_CANDIDATS_ID)
    salon_archive = bot.get_channel(SALON_ARCHIVES_ANNONCES_ID)

    if not source_channel:
        await interaction.followup.send(f"❌ Salon de travail introuvable (`{SALON_ANNONCES_TRAVAIL_ID}`).", ephemeral=True)
        return
    if not salon_candidats:
        await interaction.followup.send(f"❌ Salon candidats introuvable (`{SALON_ANNONCES_CANDIDATS_ID}`).", ephemeral=True)
        return

    messages = [msg async for msg in source_channel.history(limit=50, oldest_first=True)]
    messages_annonces = []

    for m in messages:
        if m.author.bot:
            continue
        contenu = m.content.strip()
        if contenu.startswith("📋 **Texte brut") or contenu.startswith("```"):
            continue
        if contenu:
            messages_annonces.append(contenu)

    if not messages_annonces:
        for m in messages:
            contenu = m.content.strip()
            if "```" in contenu:
                match = re.search(r"```(?:text)?\n?(.*?)\n?```", contenu, re.DOTALL)
                if match:
                    messages_annonces.append(match.group(1).strip())

    if not messages_annonces:
        await interaction.followup.send(f"❌ Aucun texte d'annonce trouvé dans {source_channel.mention}.", ephemeral=True)
        return

    texte_complet = "\n\n".join(messages_annonces)
    morceaux = decouper_texte_intelligent(texte_complet, limite=1900)

    for bloc in morceaux:
        await salon_candidats.send(bloc)
        await asyncio.sleep(0.4)

    if salon_archive:
        date_str = datetime.datetime.now(ZoneInfo("Europe/Paris")).strftime("%d/%m/%Y à %H:%M")
        embed_arch = discord.Embed(
            title=f"📦 ARCHIVE ANNONCE — {date_str}",
            description=texte_complet if len(texte_complet) <= 3900 else None,
            color=discord.Color.blue()
        )
        embed_arch.set_footer(text=f"Posté dans #{salon_candidats.name} par {interaction.user.display_name}")

        if len(texte_complet) > 3900:
            await salon_archive.send(f"📦 **ARCHIVE ANNONCE — {date_str} (Posté dans {salon_candidats.mention})**")
            for bloc in morceaux:
                await salon_archive.send(bloc)
        else:
            await salon_archive.send(embed=embed_arch)

    for m in messages:
        try:
            await m.delete()
            await asyncio.sleep(0.2)
        except Exception:
            pass

    await interaction.followup.send(
        f"✅ **Annonce publiée avec succès !**\n"
        f"- 📢 Diffusée dans {salon_candidats.mention}\n"
        f"- 📦 Archivée dans <#{SALON_ARCHIVES_ANNONCES_ID}>\n"
        f"- 🧹 {source_channel.mention} a été vidé.",
        ephemeral=True
    )


# ========================================================
# 18. GESTION DES PRÉFIXES DE PSEUDOS (TAGS RÔLES)
# ========================================================

async def appliquer_tag_role(guild: discord.Guild, nom_role: str, tag: str) -> dict:
    """Ajoute un préfixe (ex: [SPEC]) aux pseudos des membres possédant un rôle."""
    role = discord.utils.get(guild.roles, name=nom_role)
    if not role:
        return {"succes": False, "erreur": f"Rôle **{nom_role}** introuvable."}

    tag_propre = f"{tag.strip()} "
    modifies = 0
    deja_faits = 0
    erreurs = 0

    async for member in guild.fetch_members(limit=None):
        if member.bot or role not in member.roles:
            continue

        pseudo_actuel = member.display_name

        if pseudo_actuel.lower().startswith(tag.lower()):
            deja_faits += 1
            continue

        if member.top_role >= guild.me.top_role and member.id != guild.me.id:
            erreurs += 1
            continue

        longueur_dispo = 32 - len(tag_propre)
        nouveau_pseudo = f"{tag_propre}{pseudo_actuel[:longueur_dispo].strip()}"

        try:
            await member.edit(nick=nouveau_pseudo, reason=f"Application du tag {tag}")
            modifies += 1
            await asyncio.sleep(0.4)
        except Exception as e:
            print(f"Impossible de renommer {member.display_name}: {e}")
            erreurs += 1

    return {
        "succes": True,
        "modifies": modifies,
        "deja_faits": deja_faits,
        "erreurs": erreurs,
        "total": len([m for m in role.members if not m.bot])
    }


# ========================================================
# 19. ROAST ADAPTATIF DRÔLE & BIENVEILLANT (SECOND DEGRÉ)
# ========================================================

@bot.tree.command(
    name="roast",
    description="Envoie un taquet plein d'esprit, drôle et bon enfant (100% second degré)."
)
@app_commands.describe(
    cible="Le membre à taquiner",
    contexte="Optionnel : contexte particulier pour orienter la vanne"
)
@app_commands.check(est_orga_ou_admin)
async def roast_cmd(
    interaction: discord.Interaction,
    cible: discord.Member,
    contexte: str = None
):
    await interaction.response.defer()
    guild = interaction.guild

    role_spectateur = discord.utils.get(guild.roles, name=ROLE_SPECTATEURS_NAME)
    role_orga = discord.utils.get(guild.roles, name=ROLE_ORGAS_NAME)

    if role_orga and role_orga in cible.roles:
        statut = "ORGA"
        instruction_statut = "La cible est un Orga. Taquine-le gentiment sur son zèle, ses règles alambiquées, ses retards d'animation ou ses airs de grand maître du jeu."
    elif role_spectateur and role_spectateur in cible.roles:
        statut = "SPECTATEUR"
        instruction_statut = "La cible est un Spectateur. Taquine-le sur son rôle de sélectionneur assis dans son canapé, son stock infini de popcorn et ses pronostics toujours à côté de la plaque."
    else:
        statut = "CANDIDAT"
        instruction_statut = "La cible est un Candidat. Taquine-le sur ses hésitations stratégiques, ses fausses promesses maladroites, sa discrétion sur le camp ou ses talents d'acteur ratés."

    messages_recents = []
    maintenant = datetime.datetime.now(datetime.timezone.utc)
    depuis = maintenant - datetime.timedelta(days=3)

    for ch in guild.text_channels:
        if ch.name.startswith("🔒arch-") or ch.name.lower() == "log-deplacements":
            continue

        try:
            async for msg in ch.history(limit=50, after=depuis, oldest_first=False):
                if msg.author.id == cible.id and msg.content.strip():
                    messages_recents.append(f"- {msg.content.strip()[:200]}")
                if len(messages_recents) >= 25:
                    break
        except Exception:
            continue

        if len(messages_recents) >= 25:
            break

    contexte_messages = "\n".join(messages_recents) if messages_recents else "Aucun message récent (chambre-le gentiment sur son mode fantôme)."
    contexte_orga = f"Contexte imposé par l'organisation : {contexte}" if contexte else ""

    prompt = (
        "Tu es un humoriste et maître de cérémonie dans un jeu d'aventure amical.\n"
        "Ton rôle est d'envoyer un roast plein d'esprit, drôle, créatif et taquin, mais avec BIENVEILLANCE et complicité.\n\n"
        f"CIBLE DU ROAST : {cible.display_name} (Statut : {statut})\n"
        f"CADRAGE STATUT : {instruction_statut}\n\n"
        f"SES MESSAGES SUR LE SERVEUR :\n{contexte_messages}\n\n"
        f"{contexte_orga}\n\n"
        "RÈGLES D'OR DE LA BIENVEILLANCE ET DE L'HUMOUR :\n"
        "1. SECOND DEGRÉ ABSOLU : C'est du chambrage entre potes. Reste bon enfant, zéro méchanceté gratuite, zéro attaque personnelle dégradante.\n"
        "2. CRÉATIF ET INATTENDU : Évite les clichés réchauffés de télé-réalité. Rebondis avec finesse sur ses messages, ses tics de langage, son énergie ou ses contradictions dans le jeu.\n"
        "3. FORME : 2 à 4 phrases bien ficelées qui font sourire la personne et tout le serveur.\n"
        "4. Renvoie UNIQUEMENT le texte du roast sans message introductif."
    )

    try:
        response = await asyncio.to_thread(
            gemini_client.models.generate_content,
            model=MODEL_NAME,
            contents=prompt
        )
        punchline = response.text.strip()
    except Exception as e:
        punchline = f"{cible.mention}, j'allais te sortir ma meilleure vanne, mais ta présence ici est déjà un divertissement en soi !"

    badge = "🍿 [SPECTATEUR]" if statut == "SPECTATEUR" else ("🛠️ [STAFF]" if statut == "ORGA" else "🌴 [CANDIDAT]")
    await interaction.followup.send(f"🔥 **ROAST (100% Love & Second Degré) — {badge}** {cible.mention}\n\n{punchline}")


# ========================================================
# 20. COMMANDE DE PRAISE / COMPLIMENT THÉÂTRAL & DRÔLE
# ========================================================

@bot.tree.command(
    name="praise",
    description="Envoie une ode / compliment exagéré, hilarant et plein d'amour à un membre."
)
@app_commands.describe(
    cible="Le membre à glorifier",
    contexte="Optionnel : contexte particulier (ex: a carry l'épreuve, met l'ambiance, orga au top...)"
)
@app_commands.check(est_orga_ou_admin)
async def praise_cmd(
    interaction: discord.Interaction,
    cible: discord.Member,
    contexte: str = None
):
    await interaction.response.defer()
    guild = interaction.guild

    role_spectateur = discord.utils.get(guild.roles, name=ROLE_SPECTATEURS_NAME)
    role_orga = discord.utils.get(guild.roles, name=ROLE_ORGAS_NAME)

    if role_orga and role_orga in cible.roles:
        statut = "ORGA"
        instruction_statut = (
            "La cible est un Orga. Glorifie son travail de génie, sa patience infinie avec les candidats "
            "et son statut de divinité bienveillante qui fait tourner la boutique."
        )
    elif role_spectateur and role_spectateur in cible.roles:
        statut = "SPECTATEUR"
        instruction_statut = (
            "La cible est un Spectateur. Traite-le comme l'analyste le plus brillant de la commu, "
            "le roi incontesté du popcorn et le pilier moral de la tribune."
        )
    else:
        statut = "CANDIDAT"
        instruction_statut = (
            "La cible est un Candidat. Encense sa présence solaire, son génie tactique (même s'il est bancal), "
            "son mental d'acier ou sa simple capacité à survivre avec panache."
        )

    messages_recents = []
    maintenant = datetime.datetime.now(datetime.timezone.utc)
    depuis = maintenant - datetime.timedelta(days=3)

    for ch in guild.text_channels:
        if ch.name.startswith("🔒arch-") or ch.name.lower() == "log-deplacements":
            continue

        try:
            async for msg in ch.history(limit=50, after=depuis, oldest_first=False):
                if msg.author.id == cible.id and msg.content.strip():
                    messages_recents.append(f"- {msg.content.strip()[:200]}")
                if len(messages_recents) >= 25:
                    break
        except Exception:
            continue

        if len(messages_recents) >= 25:
            break

    contexte_messages = "\n".join(messages_recents) if messages_recents else "Aucun message récent (glorifie son aura mystérieuse et son silence de légende)."
    contexte_orga = f"Contexte imposé par l'organisation : {contexte}" if contexte else ""

    prompt = (
        "Tu es le fan numéro un, poète officiel et maître de cérémonie lyrique d'un jeu d'aventure.\n"
        "Ton rôle est de faire un compliment ULTRA-EXAGÉRÉ, hilarant, plein d'emphase et d'amour à la cible.\n\n"
        f"CIBLE : {cible.display_name} (Statut : {statut})\n"
        f"CADRAGE STATUT : {instruction_statut}\n\n"
        f"SES MESSAGES SUR LE SERVEUR :\n{contexte_messages}\n\n"
        f"{contexte_orga}\n\n"
        "RÈGLES D'OR DE LA GLORIFICATION :\n"
        "1. EXAGÉRATION TOTALE : Traite la personne comme une légende vivante, un monument de charisme ou un stratège niveau 3000 QI.\n"
        "2. ANCRAGE DRÔLE : Utilise ses vrais messages, tics de phrases ou faits d'armes pour transformer des détails banals en exploits mythiques.\n"
        "3. FORME : 2 à 4 phrases lyriques, rythmées et solennelles.\n"
        "4. Renvoie UNIQUEMENT le texte du compliment sans formule d'introduction."
    )

    try:
        response = await asyncio.to_thread(
            gemini_client.models.generate_content,
            model=MODEL_NAME,
            contents=prompt
        )
        eloge = response.text.strip()
    except Exception as e:
        eloge = f"{cible.mention}, même les étoiles refusent de briller quand tu es là tellement tu leur fais de l'ombre !"

    badge = "🍿 [SPECTATEUR STAR]" if statut == "SPECTATEUR" else ("🛠️ [DIVINITÉ DU STAFF]" if statut == "ORGA" else "🌴 [LÉGENDE DE L'ÎLE]")
    await interaction.followup.send(f"👑 **PRAISE & GLOIRE — {badge}** {cible.mention}\n\n{eloge}")


# ========================================================
# 21. STATISTIQUES D'ACTIVITÉ : COMPTEUR DE MESSAGES
# ========================================================

@bot.tree.command(
    name="stats_messages_candidats",
    description="Affiche le nombre de messages envoyés par chaque candidat dans les salons de jeu."
)
@app_commands.describe(
    periode="Période d'analyse des messages",
    role_equipe="Optionnel : filtrer uniquement les candidats d'une équipe précise"
)
@app_commands.choices(periode=[
    app_commands.Choice(name="📅 Aujourd'hui (depuis 00h00 heure de Paris)", value="aujourdhui"),
    app_commands.Choice(name="⏱️ Dernières 24 heures", value="24h"),
    app_commands.Choice(name="⏳ Dernières 48 heures", value="48h"),
    app_commands.Choice(name="♾️ Tout l'historique récent (Max 300 msg/salon)", value="tout")
])
@app_commands.check(est_orga_ou_admin)
async def stats_messages_candidats(
    interaction: discord.Interaction,
    periode: app_commands.Choice[str] = None,
    role_equipe: discord.Role = None
):
    await interaction.response.defer(ephemeral=True)
    guild = interaction.guild

    choix_periode = periode.value if periode else "aujourdhui"
    tz_paris = ZoneInfo("Europe/Paris")
    maintenant = datetime.datetime.now(tz_paris)

    date_limite_utc = None
    if choix_periode == "aujourdhui":
        debut_jour_paris = maintenant.replace(hour=0, minute=0, second=0, microsecond=0)
        date_limite_utc = debut_jour_paris.astimezone(datetime.timezone.utc)
        texte_periode = f"Aujourd'hui ({maintenant.strftime('%d/%m/%Y')} depuis 00h00)"
    elif choix_periode == "24h":
        date_limite_utc = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=24)
        texte_periode = "Dernières 24 heures"
    elif choix_periode == "48h":
        date_limite_utc = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=48)
        texte_periode = "Dernières 48 heures"
    else:
        texte_periode = "Historique récent complet"

    role_spectateurs = discord.utils.get(guild.roles, name=ROLE_SPECTATEURS_NAME)
    role_orgas = discord.utils.get(guild.roles, name=ROLE_ORGAS_NAME)

    compteur_candidats = {}

    async for member in guild.fetch_members(limit=None):
        if member.bot:
            continue
        if role_equipe and role_equipe not in member.roles:
            continue
        if role_orgas and role_orgas in member.roles:
            continue
        if role_spectateurs and role_spectateurs in member.roles and not role_equipe:
            continue

        compteur_candidats[member.id] = {
            "nom": member.display_name,
            "mention": member.mention,
            "count": 0
        }

    if not compteur_candidats:
        await interaction.followup.send("❌ Aucun candidat trouvé pour cette sélection.", ephemeral=True)
        return

    total_messages_jeu = 0
    for channel in guild.text_channels:
        if not est_categorie_candidate(channel.category) and channel.name.lower() != "log-deplacements":
            continue
        if channel.name.startswith("🔒arch-"):
            continue

        try:
            async for msg in channel.history(limit=300, after=date_limite_utc, oldest_first=False):
                if not msg.author.bot and msg.author.id in compteur_candidats:
                    compteur_candidats[msg.author.id]["count"] += 1
                    total_messages_jeu += 1
        except Exception:
            continue

    classement = sorted(compteur_candidats.values(), key=lambda x: x["count"], reverse=True)

    lignes_stats = []
    for i, c in enumerate(classement, 1):
        icone = "🥇" if i == 1 else ("🥈" if i == 2 else ("🥉" if i == 3 else f"`#{i}`"))
        lignes_stats.append(f"{icone} **{c['nom']}** ({c['mention']}) : **{c['count']}** message(s)")

    description = f"⏱️ **Période :** `{texte_periode}`\n"
    description += f"💬 **Total messages analysés :** `{total_messages_jeu}`\n"
    if role_equipe:
        description += f"👥 **Équipe :** {role_equipe.mention}\n"
    description += "\n━━━━━━━━━━━━━━━━━━━━━━\n\n" + "\n".join(lignes_stats)

    embed = discord.Embed(
        title="📊 ACTIVITÉ & STATISTIQUES DES CANDIDATS",
        description=description if len(description) <= 3900 else description[:3900] + "\n...",
        color=discord.Color.blue()
    )
    embed.set_footer(text="Comptabilisé dans les camps, confessionnaux et duos.")

    await interaction.followup.send(embed=embed, ephemeral=True)


# ========================================================
# 22. ROAST HARDCORE (ANALYSE COMPORTEMENTALE PURE)
# ========================================================

@bot.tree.command(
    name="roast_hardcore",
    description="Analyse au laser les messages d'un membre pour un clash chirurgical, inventif et sans filtre KL."
)
@app_commands.describe(
    cible="Le membre à passer au crible",
    contexte="Optionnel : un détail ou contexte particulier pour appuyer là où ça fait mal"
)
@app_commands.check(est_orga_ou_admin)
async def roast_hardcore_cmd(
    interaction: discord.Interaction,
    cible: discord.Member,
    contexte: str = None
):
    await interaction.response.defer()
    guild = interaction.guild

    messages_recents = []
    maintenant = datetime.datetime.now(datetime.timezone.utc)
    depuis = maintenant - datetime.timedelta(days=4)

    for ch in guild.text_channels:
        if ch.name.startswith("🔒arch-") or ch.name.lower() == "log-deplacements":
            continue

        try:
            async for msg in ch.history(limit=60, after=depuis, oldest_first=False):
                if msg.author.id == cible.id and msg.content.strip():
                    messages_recents.append(f"[#{ch.name}] {msg.content.strip()[:200]}")
                if len(messages_recents) >= 30:
                    break
        except Exception:
            continue

        if len(messages_recents) >= 30:
            break

    if not messages_recents:
        await interaction.followup.send(
            f"💀 {cible.mention}, même pas besoin d'analyse : tu n'as envoyé aucun message récent. "
            "Difficile de clasher quelqu'un qui a le charisme et la présence d'un salon vide."
        )
        return

    contexte_messages = "\n".join(messages_recents)
    contexte_orga = f"Détail supplémentaire : {contexte}" if contexte else ""

    prompt = (
        "Tu es un observateur cynique, un sniper d'ego et un maître du stand-up roast de haut niveau.\n"
        "OUBLIE TOTALEMENT les références aux jeux de survie, îles, flambeaux ou télé-réalité. "
        "Fais une autopsie brute, inventive et ultra-précise de la PERSONNE à travers ses propres écrits sur Discord.\n\n"
        f"CIBLE DU CLASH : {cible.display_name}\n\n"
        f"EXTRAITS DE SES VRAIS MESSAGES RÉCENTS SUR LE SERVEUR :\n{contexte_messages}\n\n"
        f"{contexte_orga}\n\n"
        "DIRECTIVES DU ROAST CHIRURGICAL :\n"
        "1. PRÉCISION ET CITATIONS : Rebondis sur ses tournures exactes, ses hésitations, ses contradictions flagrantes, son usage excessif d'émojis/ponctuation ou ses postures ridicules.\n"
        "2. ATTAQUE PSYCHOLOGIQUE : Moque-toi de son besoin d'attention, de ses justifications bancales, de sa fausse assurance ou de son énergie de victime incomprise.\n"
        "3. SANS INSULTE NI HAINE : Pas de grossièretés basiques, d'insultes dégradantes ou de discrimination. L'impact doit venir de la justesse de l'observation et du cynisme élégant.\n"
        "4. RYTHME : 3 à 5 phrases courtes, denses et percutantes qui montent en puissance.\n"
        "5. Renvoie UNIQUEMENT le texte du clash, sans intro ni conclusion."
    )

    try:
        response = await asyncio.to_thread(
            gemini_client.models.generate_content,
            model=MODEL_NAME,
            contents=prompt
        )
        punchline = response.text.strip()
    except Exception as e:
        punchline = f"{cible.mention}, j'ai essayé d'analyser tes messages, mais le niveau de vide sidéral a fait surchauffer l'algorithme."

    await interaction.followup.send(f"⚡ **ROAST HARDCORE — AUTOPSIE** {cible.mention}\n\n{punchline}")


# ========================================================
# 23. COMMANDES DE COMPOSITION INTERACTIVE DES ÉQUIPES
# ========================================================

@bot.tree.command(
    name="lancer_composition_equipes",
    description="Lance la session interactive de sélection des équipes au tour par tour entre 2 capitaines."
)
@app_commands.describe(
    capitaine_1="Le premier capitaine à choisir",
    role_equipe_1="Le rôle de la 1ère équipe (ex: @Rouge)",
    capitaine_2="Le deuxième capitaine",
    role_equipe_2="Le rôle de la 2ème équipe (ex: @Jaune)",
    salon="Optionnel : salon où se déroule la sélection (par défaut : salon actuel)"
)
@app_commands.check(est_orga_ou_admin)
async def lancer_composition_equipes(
    interaction: discord.Interaction,
    capitaine_1: discord.Member,
    role_equipe_1: discord.Role,
    capitaine_2: discord.Member,
    role_equipe_2: discord.Role,
    salon: discord.TextChannel = None
):
    await interaction.response.defer(ephemeral=True)
    target_channel = salon or interaction.channel

    if capitaine_1.id == capitaine_2.id:
        await interaction.followup.send("❌ Les deux capitaines doivent être des membres distincts.", ephemeral=True)
        return

    try:
        await capitaine_1.add_roles(role_equipe_1, reason="Capitaine Équipe 1")
        await capitaine_2.add_roles(role_equipe_2, reason="Capitaine Équipe 2")
    except discord.Forbidden:
        await interaction.followup.send("❌ Erreur : Le bot n'a pas les permissions pour modifier les rôles de ces capitaines.", ephemeral=True)
        return

    ETAT_COMPOSITION["actif"] = True
    ETAT_COMPOSITION["channel_id"] = target_channel.id
    ETAT_COMPOSITION["capitaine_1"] = capitaine_1
    ETAT_COMPOSITION["role_1"] = role_equipe_1
    ETAT_COMPOSITION["capitaine_2"] = capitaine_2
    ETAT_COMPOSITION["role_2"] = role_equipe_2
    ETAT_COMPOSITION["tour"] = 1

    embed_intro = discord.Embed(
        title="⚔️ LA COMPOSITION DES ÉQUIPES COMMENCE !",
        description=(
            f"Les chefs de tribus ont été désignés :\n\n"
            f"👑 **Capitaine 1 :** {capitaine_1.mention} ➔ {role_equipe_1.mention}\n"
            f"👑 **Capitaine 2 :** {capitaine_2.mention} ➔ {role_equipe_2.mention}\n\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "📌 **Règles de la sélection :**\n"
            "- Chaque capitaine mentionne à tour de rôle le candidat qu'il souhaite intégrer.\n"
            "- Le rôle est attribué instantanément et automatiquement.\n\n"
            f"👉 **C'est parti ! {capitaine_1.mention}, mentionne le premier aventurier que tu choisis !**"
        ),
        color=discord.Color.gold()
    )
    embed_intro.set_footer(text="Système de Draft automatique • Mentionnez un membre pour le recruter")

    await target_channel.send(embed=embed_intro)
    await interaction.followup.send(f"✅ Composition des équipes lancée avec succès dans {target_channel.mention} !", ephemeral=True)


@bot.tree.command(
    name="arreter_composition_equipes",
    description="Arrête et clôture la session de sélection des équipes."
)
@app_commands.check(est_orga_ou_admin)
async def arreter_composition_equipes(interaction: discord.Interaction):
    if not ETAT_COMPOSITION["actif"]:
        await interaction.response.send_message("❌ Aucune session de composition d'équipes n'est actuellement en cours.", ephemeral=True)
        return

    ETAT_COMPOSITION["actif"] = False
    ch_id = ETAT_COMPOSITION["channel_id"]
    r1 = ETAT_COMPOSITION["role_1"]
    r2 = ETAT_COMPOSITION["role_2"]

    channel = bot.get_channel(ch_id) or interaction.channel

    embed_fin = discord.Embed(
        title="🛑 COMPOSITION DES ÉQUIPES TERMINÉE",
        description=(
            f"Les tribus {r1.mention} et {r2.mention} sont désormais formées et prêtes pour l'aventure !\n\n"
            f"👥 **Membres {r1.name} :** {len(r1.members)}\n"
            f"👥 **Membres {r2.name} :** {len(r2.members)}"
        ),
        color=discord.Color.dark_grey()
    )
    await channel.send(embed=embed_fin)
    await interaction.response.send_message("✅ Session de composition des équipes clôturée.", ephemeral=True)


# ========================================================
# 24. COMMANDE DE TEASING D'ANNONCE (STYLE KOH-LANTA SOBRE & PROPRE)
# ========================================================

@bot.tree.command(
    name="teasing_annonce",
    description="Publie un teasing sobre avec compte à rebours dynamique avant une annonce."
)
@app_commands.describe(
    minutes="Temps d'attente en minutes avant l'annonce (ex: 5, 10, 30)",
    titre_teasing="Optionnel : Intitulé du teasing (ex: Conseil, Épreuve, Destins Liés...)",
    salon_destination="Optionnel : Salon cible (par défaut : salon annonces candidats)"
)
@app_commands.check(est_orga_ou_admin)
async def teasing_annonce(
    interaction: discord.Interaction,
    minutes: int,
    titre_teasing: str = "COMMUNICATION OFFICIELLE",
    salon_destination: discord.TextChannel = None
):
    await interaction.response.defer(ephemeral=True)

    dest_channel = salon_destination or bot.get_channel(SALON_ANNONCES_CANDIDATS_ID) or interaction.channel
    if not isinstance(dest_channel, discord.TextChannel):
        await interaction.followup.send("❌ Le salon cible doit être un salon textuel.", ephemeral=True)
        return

    maintenant_utc = datetime.datetime.now(datetime.timezone.utc)
    fin_attente = maintenant_utc + datetime.timedelta(minutes=minutes)
    timestamp_fin = int(fin_attente.timestamp())

    embed_teasing = discord.Embed(
        title=f"📜 ━━━ **{titre_teasing.upper()}** ━━━",
        description=(
            "🔥 **Aventuriers, tenez-vous prêts pour l'annonce qui arrive !**\n\n"
            "```yaml\n"
            "Statut : Transmission imminente\n"
            "Accès  : Tous les participants\n"
            "```\n"
            f"⏳ **Révélation :** <t:{timestamp_fin}:R> *(à <t:{timestamp_fin}:T>)*\n\n"
            "⚠️ *Restez attentifs sur ce salon. La sentence sera irrévocable.*"
        ),
        color=discord.Color.from_rgb(220, 150, 30)
    )
    embed_teasing.set_footer(
        text="Koh-Lanta • Message de l'Organisation",
        icon_url=interaction.guild.icon.url if interaction.guild.icon else None
    )

    await dest_channel.send(embed=embed_teasing)
    await interaction.followup.send(
        f"✅ Teasing envoyé dans {dest_channel.mention} (Révélation : <t:{timestamp_fin}:T>) !",
        ephemeral=True
    )


# ========================================================
# 25. SALONS D'ÉPREUVES GROUPÉES & VOCAUX INDIVIDUELS
# ========================================================

@bot.tree.command(
    name="creer_vocaux_individuels",
    description="Génère un salon vocal individuel privé pour chaque membre ayant un rôle d'équipe."
)
@app_commands.describe(
    role_equipe="Le rôle d'équipe ciblé (ex: @Jaune, @Rouge ou rôle candidats)",
    nom_categorie="Nom de la catégorie où créer les vocaux individuels"
)
@app_commands.check(est_orga_ou_admin)
async def creer_vocaux_individuels(
    interaction: discord.Interaction,
    role_equipe: discord.Role,
    nom_categorie: str
):
    await interaction.response.defer(ephemeral=True)
    guild = interaction.guild

    membres = [m for m in role_equipe.members if not m.bot]
    if not membres:
        await interaction.followup.send(f"❌ Aucun membre trouvé avec le rôle {role_equipe.mention}.", ephemeral=True)
        return

    clean_cat_name = nettoyer_texte(nom_categorie)
    categorie = discord.utils.find(lambda c: nettoyer_texte(c.name) == clean_cat_name, guild.categories)
    if not categorie:
        categorie = await guild.create_category(nom_categorie)

    role_spectateurs = discord.utils.get(guild.roles, name=ROLE_SPECTATEURS_NAME)
    role_orgas = discord.utils.get(guild.roles, name=ROLE_ORGAS_NAME)

    crees = 0
    for membre in membres:
        role_perso = trouver_role_personnel(membre, role_equipe)

        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False, connect=False),
            guild.me: discord.PermissionOverwrite(view_channel=True, connect=True, speak=True, mute_members=True)
        }

        if role_perso:
            overwrites[role_perso] = discord.PermissionOverwrite(
                view_channel=True, connect=True, speak=True, stream=True, use_voice_activation=True
            )
        else:
            overwrites[membre] = discord.PermissionOverwrite(
                view_channel=True, connect=True, speak=True, stream=True, use_voice_activation=True
            )

        if role_spectateurs:
            overwrites[role_spectateurs] = get_spectateur_voice_overwrites()

        if role_orgas:
            overwrites[role_orgas] = discord.PermissionOverwrite(
                view_channel=True, connect=True, speak=True, mute_members=True, deafen_members=True, move_members=True
            )

        nom_vocal = f"🔊・{formater_nom_salon(membre.display_name)}"
        await guild.create_voice_channel(name=nom_vocal, category=categorie, overwrites=overwrites)
        crees += 1
        await asyncio.sleep(0.5)

    await interaction.followup.send(
        f"✅ **{crees} salons vocaux individuels créés** dans la catégorie **{categorie.name}** !",
        ephemeral=True
    )


@bot.tree.command(
    name="creer_epreuve_groupe",
    description="Crée automatiquement un salon textuel ET un salon vocal privés dans la catégorie épreuves."
)
@app_commands.describe(
    nom_salon="Nom de base de l'épreuve (ex: epreuve-orientation, mort-subite...)",
    candidat_1="1er candidat",
    candidat_2="2ème candidat",
    candidat_3="3ème candidat (optionnel)",
    candidat_4="4ème candidat (optionnel)",
    candidat_5="5ème candidat (optionnel)",
    candidat_6="6ème candidat (optionnel)",
    candidat_7="7ème candidat (optionnel)",
    candidat_8="8ème candidat (optionnel)",
    candidat_9="9ème candidat (optionnel)",
    candidat_10="10ème candidat (optionnel)"
)
@app_commands.check(est_orga_ou_admin)
async def creer_epreuve_groupe(
    interaction: discord.Interaction,
    nom_salon: str,
    candidat_1: discord.Member,
    candidat_2: discord.Member,
    candidat_3: discord.Member = None,
    candidat_4: discord.Member = None,
    candidat_5: discord.Member = None,
    candidat_6: discord.Member = None,
    candidat_7: discord.Member = None,
    candidat_8: discord.Member = None,
    candidat_9: discord.Member = None,
    candidat_10: discord.Member = None
):
    await interaction.response.defer(ephemeral=True)
    guild = interaction.guild

    categorie = guild.get_channel(CATEGORY_EPREUVE_ID)
    if not categorie or not isinstance(categorie, discord.CategoryChannel):
        await interaction.followup.send(f"❌ Catégorie Épreuves introuvable (ID: `{CATEGORY_EPREUVE_ID}`).", ephemeral=True)
        return

    participants = [c for c in [candidat_1, candidat_2, candidat_3, candidat_4, candidat_5, candidat_6, candidat_7, candidat_8, candidat_9, candidat_10] if c is not None]
    participants = list(set(participants))

    role_spectateurs = discord.utils.get(guild.roles, name=ROLE_SPECTATEURS_NAME)
    role_orgas = discord.utils.get(guild.roles, name=ROLE_ORGAS_NAME)

    # 1. Overwrites Textuel
    overwrites_text = {
        guild.default_role: discord.PermissionOverwrite(view_channel=False, read_messages=False),
        guild.me: discord.PermissionOverwrite(view_channel=True, read_messages=True, send_messages=True)
    }
    # 2. Overwrites Vocal
    overwrites_voice = {
        guild.default_role: discord.PermissionOverwrite(view_channel=False, connect=False),
        guild.me: discord.PermissionOverwrite(view_channel=True, connect=True, speak=True, mute_members=True)
    }

    for p in participants:
        r_perso = trouver_role_personnel(p)
        cible_perm = r_perso if r_perso else p

        overwrites_text[cible_perm] = discord.PermissionOverwrite(
            view_channel=True, read_messages=True, read_message_history=True, send_messages=True
        )
        overwrites_voice[cible_perm] = discord.PermissionOverwrite(
            view_channel=True, connect=True, speak=True, stream=True, use_voice_activation=True
        )

    if role_spectateurs:
        overwrites_text[role_spectateurs] = get_spectateur_overwrites()
        overwrites_voice[role_spectateurs] = get_spectateur_voice_overwrites()

    if role_orgas:
        overwrites_text[role_orgas] = discord.PermissionOverwrite(
            view_channel=True, read_messages=True, read_message_history=True, send_messages=True
        )
        overwrites_voice[role_orgas] = discord.PermissionOverwrite(
            view_channel=True, connect=True, speak=True, mute_members=True, deafen_members=True, move_members=True
        )

    nom_clean = formater_nom_salon(nom_salon)

    # Création simultanée des deux salons
    salon_texte = await guild.create_text_channel(
        name=f"⚔️・{nom_clean}",
        category=categorie,
        overwrites=overwrites_text
    )
    salon_vocal = await guild.create_voice_channel(
        name=f"🔊・{nom_clean}",
        category=categorie,
        overwrites=overwrites_voice
    )

    mentions = ", ".join([p.mention for p in participants])
    await salon_texte.send(
        f"⚔️ **SALON D'ÉPREUVE GROUPÉE**\n"
        f"Bienvenue {mentions}.\n"
        f"🔊 Le salon vocal associé est disponible : {salon_vocal.mention}"
    )

    await interaction.followup.send(
        f"✅ **Duo Écrit + Vocal créé dans {categorie.name} !**\n"
        f"- 💬 **Textuel :** {salon_texte.mention}\n"
        f"- 🔊 **Vocal :** {salon_vocal.mention}\n"
        f"👥 **Candidats autorisés ({len(participants)}) :** {mentions}",
        ephemeral=True
    )

@bot.tree.command(
    name="supprimer_epreuve_groupe",
    description="Supprime un salon d'épreuve une fois l'épreuve terminée."
)
@app_commands.describe(salon="Optionnel : le salon d'épreuve à supprimer (par défaut : salon actuel)")
@app_commands.check(est_orga_ou_admin)
async def supprimer_epreuve_groupe(interaction: discord.Interaction, salon: discord.abc.GuildChannel = None):
    await interaction.response.defer(ephemeral=True)
    target_channel = salon or interaction.channel

    nom_salon = target_channel.name
    try:
        await target_channel.delete(reason=f"Épreuve terminée par {interaction.user.display_name}")
        if target_channel.id != interaction.channel_id:
            await interaction.followup.send(f"🗑️ Le salon d'épreuve **{nom_salon}** a été supprimé avec succès.", ephemeral=True)
    except Exception as e:
        await interaction.followup.send(f"❌ Impossible de supprimer le salon : {e}", ephemeral=True)


# ========================================================
# 26. MESSAGE SECRET ÉPHÉMÈRE EN CONFESSIONNAL
# ========================================================

class SecretConfessionnalView(discord.ui.View):
    def __init__(self, candidat_id: int, texte_secret: str):
        super().__init__(timeout=None)
        self.candidat_id = candidat_id
        self.texte_secret = texte_secret

    @discord.ui.button(label="👁️ RÉVÉLER MON CODE SECRET", style=discord.ButtonStyle.danger, custom_id="btn_reveal_secret")
    async def reveler_secret(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=True)

        if interaction.user.id != self.candidat_id and not interaction.user.guild_permissions.administrator:
            await interaction.followup.send(
                "⛔ **Accès refusé :** Ce secret est personnel et réservé au candidat de ce confessionnal.", 
                ephemeral=True
            )
            return

        embed_perso = discord.Embed(
            title="🗝️ TON CODE SECRET PERSONNEL",
            description=(
                f"Voici ta transmission secrète :\n\n"
                f"```{self.texte_secret}```\n"
                "*(Ce message est éphémère : tu es le seul à le voir sur ton écran)*"
            ),
            color=discord.Color.gold()
        )
        await interaction.followup.send(embed=embed_perso, ephemeral=True)


@bot.tree.command(
    name="deposer_secret_confessionnal",
    description="Dépose un bouton à secret dans le confessionnal (visible uniquement par le candidat en éphémère)."
)
@app_commands.describe(
    candidat="Le candidat concerné",
    texte_secret="Le code secret, énigme ou consigne confidentielle",
    salon="Optionnel : confessionnal cible (par défaut : salon actuel)"
)
@app_commands.check(est_orga_ou_admin)
async def deposer_secret_confessionnal(
    interaction: discord.Interaction,
    candidat: discord.Member,
    texte_secret: str,
    salon: discord.TextChannel = None
):
    await interaction.response.defer(ephemeral=True)
    target_channel = salon or interaction.channel

    view = SecretConfessionnalView(candidat_id=candidat.id, texte_secret=texte_secret)

    embed_annonce = discord.Embed(
        title="🗝️ TRANSMISSION CONFIDENTIELLE DE L'ORGANISATION",
        description=(
            f"{candidat.mention}, une information secrète a été déposée dans ton confessionnal.\n\n"
            "👉 **Clique sur le bouton rouge ci-dessous pour l'afficher sur ton écran.**\n\n"
            "*(Sécurité active : aucun spectateur ne peut voir son contenu)*"
        ),
        color=discord.Color.dark_red()
    )
    embed_annonce.set_footer(text="Système de confidentialité Koh-Lanta")

    await target_channel.send(content=candidat.mention, embed=embed_annonce, view=view)
    await interaction.followup.send(
        f"✅ Message secret déposé dans {target_channel.mention} pour {candidat.mention} (invisible aux spectateurs) !",
        ephemeral=True
    )


@bot.tree.command(
    name="creer_salons_depuis_message",
    description="Crée les salons de binômes directement à partir du message de tirage validé."
)
@app_commands.describe(
    message_id_ou_lien="L'ID ou le lien du message Discord avec le tirage des Destins Liés",
    nom_categorie="Nom de la catégorie où créer les salons (ex: 🔥 DESTINS LIÉS)"
)
@app_commands.check(est_orga_ou_admin)
async def creer_salons_depuis_message(
    interaction: discord.Interaction,
    message_id_ou_lien: str,
    nom_categorie: str = "🔥 DESTINS LIÉS"
):
    await interaction.response.defer(ephemeral=True)
    guild = interaction.guild

    msg_id = message_id_ou_lien.strip().split("/")[-1]
    try:
        msg_id_int = int(msg_id)
    except ValueError:
        await interaction.followup.send("❌ Lien ou ID de message invalide.", ephemeral=True)
        return

    target_msg = None
    try:
        target_msg = await interaction.channel.fetch_message(msg_id_int)
    except Exception:
        for ch in guild.text_channels:
            try:
                target_msg = await ch.fetch_message(msg_id_int)
                if target_msg:
                    break
            except Exception:
                continue

    if not target_msg or not target_msg.embeds:
        await interaction.followup.send("❌ Message de tirage introuvable ou sans embed.", ephemeral=True)
        return

    description = target_msg.embeds[0].description
    lignes = [l for l in description.split("\n") if "Binôme" in l and "&" in l]
    
    if not lignes:
        await interaction.followup.send("❌ Impossible d'extraire les binômes depuis cet embed.", ephemeral=True)
        return

    binomes_recuperes = []
    for ligne in lignes:
        ids_trouves = re.findall(r"<@!?(\d+)>", ligne)
        if len(ids_trouves) >= 2:
            m1 = guild.get_member(int(ids_trouves[0]))
            m2 = guild.get_member(int(ids_trouves[1]))
            if m1 and m2:
                binomes_recuperes.append((
                    {
                        "member": m1,
                        "role": trouver_role_personnel(m1),
                        "clean_name": formater_nom_salon(m1.display_name)
                    },
                    {
                        "member": m2,
                        "role": trouver_role_personnel(m2),
                        "clean_name": formater_nom_salon(m2.display_name)
                    }
                ))

    if not binomes_recuperes:
        await interaction.followup.send("❌ Aucun membre valide trouvé dans les mentions du message.", ephemeral=True)
        return

    clean_target_name = nettoyer_texte(nom_categorie)
    existing_category = discord.utils.find(lambda c: nettoyer_texte(c.name) == clean_target_name, guild.categories)

    category_index = 1
    if existing_category:
        current_category = existing_category
        channel_count_in_current_cat = len(existing_category.channels)
    else:
        current_category = await guild.create_category(nom_categorie)
        channel_count_in_current_cat = 0

    role_spectateurs = discord.utils.get(guild.roles, name=ROLE_SPECTATEURS_NAME)
    role_orgas = discord.utils.get(guild.roles, name=ROLE_ORGAS_NAME)

    salons_crees = []
    for ca, cb in binomes_recuperes:
        if channel_count_in_current_cat >= MAX_CHANNELS_PER_CATEGORY:
            category_index += 1
            current_category = await guild.create_category(f"{nom_categorie} - {category_index}")
            channel_count_in_current_cat = 0
            await asyncio.sleep(1)

        overwrites = {
            guild.default_role: discord.PermissionOverwrite(read_messages=False, view_channel=False),
            guild.me: discord.PermissionOverwrite(read_messages=True, view_channel=True, send_messages=True)
        }

        cible_1 = ca["role"] if ca["role"] else ca["member"]
        overwrites[cible_1] = discord.PermissionOverwrite(read_messages=True, view_channel=True, send_messages=True)

        cible_2 = cb["role"] if cb["role"] else cb["member"]
        overwrites[cible_2] = discord.PermissionOverwrite(read_messages=True, view_channel=True, send_messages=True)

        if role_spectateurs:
            overwrites[role_spectateurs] = get_spectateur_overwrites()

        if role_orgas:
            overwrites[role_orgas] = discord.PermissionOverwrite(
                read_messages=True, view_channel=True, read_message_history=True, send_messages=True
            )

        nom_salon = f"🔗・{ca['clean_name']}-{cb['clean_name']}"
        salon = await guild.create_text_channel(name=nom_salon, category=current_category, overwrites=overwrites)
        channel_count_in_current_cat += 1
        salons_crees.append(salon.mention)

        await asyncio.sleep(0.5)

    await interaction.followup.send(
        f"✅ **{len(salons_crees)} salons de binômes créés avec succès** dans **{current_category.name}** !\n\n" + "\n".join(salons_crees),
        ephemeral=True
    )


# ========================================================
# 27. ANNONCE OFFICIELLE DE LA COMPOSITION DES ÉQUIPES
# ========================================================

@bot.tree.command(
    name="annoncer_equipes",
    description="Génère une annonce visuelle soignée de la composition officielle des deux tribus."
)
@app_commands.describe(
    role_equipe_1="Rôle de la première équipe (ex: @Tribu Rouge)",
    role_equipe_2="Rôle de la deuxième équipe (ex: @Tribu Jaune)",
    capitaine_1="Optionnel : Capitaine de la première équipe",
    capitaine_2="Optionnel : Capitaine de la deuxième équipe",
    nom_tribu_1="Optionnel : Nom personnalisé (ex: Coravu, Sambor, Korok...)",
    nom_tribu_2="Optionnel : Nom personnalisé (ex: Simban, Matu, Takeo...)",
    salon_destination="Optionnel : Salon cible (par défaut : salon annonces candidats)"
)
@app_commands.check(est_orga_ou_admin)
async def annoncer_equipes(
    interaction: discord.Interaction,
    role_equipe_1: discord.Role,
    role_equipe_2: discord.Role,
    capitaine_1: discord.Member = None,
    capitaine_2: discord.Member = None,
    nom_tribu_1: str = None,
    nom_tribu_2: str = None,
    salon_destination: discord.TextChannel = None
):
    await interaction.response.defer(ephemeral=True)
    guild = interaction.guild

    dest_channel = salon_destination or bot.get_channel(SALON_ANNONCES_CANDIDATS_ID) or interaction.channel
    if not isinstance(dest_channel, discord.TextChannel):
        await interaction.followup.send("❌ Le salon de destination doit être un salon textuel.", ephemeral=True)
        return

    membres_1 = [m for m in role_equipe_1.members if not m.bot]
    membres_2 = [m for m in role_equipe_2.members if not m.bot]

    if not membres_1 and not membres_2:
        await interaction.followup.send("❌ Aucun membre trouvé dans ces deux rôles d'équipe.", ephemeral=True)
        return

    lignes_tribu_1 = []
    if capitaine_1 and capitaine_1 in membres_1:
        lignes_tribu_1.append(f"👑 **{capitaine_1.display_name}** ({capitaine_1.mention}) `[Capitaine]`")
    
    for m in membres_1:
        if capitaine_1 and m.id == capitaine_1.id:
            continue
        lignes_tribu_1.append(f"▫️ **{m.display_name}** ({m.mention})")

    lignes_tribu_2 = []
    if capitaine_2 and capitaine_2 in membres_2:
        lignes_tribu_2.append(f"👑 **{capitaine_2.display_name}** ({capitaine_2.mention}) `[Capitaine]`")

    for m in membres_2:
        if capitaine_2 and m.id == capitaine_2.id:
            continue
        lignes_tribu_2.append(f"▫️ **{m.display_name}** ({m.mention})")

    titre_1 = nom_tribu_1.upper() if nom_tribu_1 else role_equipe_1.name.upper()
    titre_2 = nom_tribu_2.upper() if nom_tribu_2 else role_equipe_2.name.upper()

    texte_tribu_1 = "\n".join(lignes_tribu_1) if lignes_tribu_1 else "*Aucun membre assigné*"
    texte_tribu_2 = "\n".join(lignes_tribu_2) if lignes_tribu_2 else "*Aucun membre assigné*"

    embed = discord.Embed(
        title="🌴 ━━━ COMPOSITION OFFICIELLE DES TRIBUS ━━━ 🌴",
        description=(
            "Aventuriers, le destin a parlé !\n"
            "Les tribus sont désormais scellées. Voici la répartition officielle de vos équipes pour la suite de l'aventure :\n\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
        ),
        color=discord.Color.gold()
    )

    nom_r1_clean = nettoyer_texte(role_equipe_1.name)
    nom_r2_clean = nettoyer_texte(role_equipe_2.name)

    emoji_1 = "🔴" if "rouge" in nom_r1_clean else ("🟡" if "jaune" in nom_r1_clean else ("🔵" if "bleu" in nom_r1_clean else "🛡️"))
    emoji_2 = "🟡" if "jaune" in nom_r2_clean else ("🔴" if "rouge" in nom_r2_clean else ("🟢" if "vert" in nom_r2_clean else "⚔️"))

    embed.add_field(
        name=f"{emoji_1} TRIBU {titre_1} ({len(membres_1)} Aventuriers)",
        value=f"{role_equipe_1.mention}\n\n{texte_tribu_1}\n\n━━━━━━━━━━━━━━━━━━━━",
        inline=False
    )

    embed.add_field(
        name=f"{emoji_2} TRIBU {titre_2} ({len(membres_2)} Aventuriers)",
        value=f"{role_equipe_2.mention}\n\n{texte_tribu_2}",
        inline=False
    )

    embed.set_footer(
        text="Koh-Lanta • Que la meilleure tribu l'emporte !",
        icon_url=guild.icon.url if guild.icon else None
    )

    await dest_channel.send(
        content=f"📢 **ANNONCE OFFICIELLE DES TRIBUS** — {role_equipe_1.mention} {role_equipe_2.mention}",
        embed=embed
    )

    await interaction.followup.send(
        f"✅ Composition des équipes publiée avec succès dans {dest_channel.mention} !",
        ephemeral=True
    )

# ========================================================
# 30. BILAN & AUDIT INDIVIDUEL CANDIDAT (NOTE, POSITION & BÊTISIER)
# ========================================================

async def generer_bilan_candidat_ia(candidat_nom: str, messages_candidat: list[str], messages_sur_candidat: list[str]) -> str:
    """Génère une analyse complète (Note/10, positionnement stratégique, bêtisier) d'un joueur Discord."""
    texte_dits = "\n".join(messages_candidat) if messages_candidat else "Aucun message direct trouvé."
    texte_sur_lui = "\n".join(messages_sur_candidat) if messages_sur_candidat else "Aucun message parlant de lui trouvé."

    prompt = (
        "Tu es l'analyste en chef, juré impartial et showrunner d'un jeu de stratégie et d'éliminations SUR DISCORD (type Koh-Lanta / Survivor / Big Brother adapté sur serveur).\n"
        f"🎯 CANDIDAT CIBLÉ : **{candidat_nom}**\n\n"
        "=== CE QUE LE CANDIDAT A DIT (EXTRAITS DE SES SALONS, CONFESSIONNAUX & DUOS) ===\n"
        f"{texte_dits[:20000]}\n\n"
        "=== CE QUE LES AUTRES CANDIDATS ONT DIT SUR LUI (COMPLOTS, DUOS, ALLIANCES, VOTES) ===\n"
        f"{texte_sur_lui[:20000]}\n\n"
        "CONSIGNES DE FOND & CADRAGE DISCORD :\n"
        "1. Contexte 100% Discord : Le jeu se passe par salons textuels, MPs/duos, vocaux et logs. Oublie totalement les allusions à une île déserte, la jungle, le sable ou la survie physique.\n"
        "2. Sois lucide, percutant, objectif et sans complaisance.\n\n"
        "STRUCTURE STRICTE DU RAPPORT ATTENDUE :\n\n"
        f"## 🏆 1. LA NOTE DU JURY : [NOTE/10] — [TITRE ÉVOCATEUR]\n"
        "- Attribue une note globale sur 10 à son aventure jusqu'ici (Stratégie, Social, Survie sur le serveur, Activité).\n"
        "- Justifie la note en 2 phrases denses.\n\n"
        "## 🧭 2. POSITIONNEMENT & DYNAMIQUE STRATÉGIQUE\n"
        "- **Son rôle sur le serveur :** (Maître du jeu, suiveur, sniper, agent double, électron libre...)\n"
        "- **Alliances réelles vs Illusions :** Avec qui joue-t-il vraiment et à qui fait-il faussement confiance ?\n"
        "- **Ce qui se trame dans son dos :** Est-il ciblé ? Les autres le sous-estiment-ils ou préparent-ils un blindside ?\n\n"
        "## ⚠️ 3. FORCES & POINTS FAIBLES\n"
        "- 🟢 **Points forts :** (2 bullet points)\n"
        "- 🔴 **Erreurs & Failles :** (2 bullet points)\n\n"
        "## 🤡 4. LE BÊTISIER & LES PLUS GROSSES DINGUERIES\n"
        "- Relève 3 à 5 de ses meilleures perles, punchlines absurdes, moments de panique comiques, contradictions flagrantes ou messages lunaires postés sur le serveur.\n\n"
        "Reste concis, structuré et dynamique."
    )

    try:
        response = await asyncio.to_thread(
            gemini_client.models.generate_content,
            model=MODEL_NAME,
            contents=prompt
        )
        return response.text.strip()
    except Exception as e:
        return f"❌ Erreur lors de l'analyse IA : {e}"


@bot.tree.command(
    name="bilan_candidat",
    description="Génère le bilan complet d'un candidat : Note sur 10, analyse stratégique et bêtisier."
)
@app_commands.describe(
    candidat="Le candidat à évaluer",
    limite_par_salon="Nombre de messages récents à scanner par salon (par défaut : 80)"
)
@app_commands.check(est_orga_ou_admin)
async def bilan_candidat(
    interaction: discord.Interaction,
    candidat: discord.Member,
    limite_par_salon: int = 80
):
    await interaction.response.defer(ephemeral=True)
    guild = interaction.guild

    nom_candidat_clean = nettoyer_texte(candidat.display_name)
    pseudo_global_clean = nettoyer_texte(candidat.name)
    mention_id = str(candidat.id)

    messages_candidat = []
    messages_sur_candidat = []

    await interaction.followup.send(
        f"⏳ **Collecte et analyse de l'aventure de {candidat.mention} en cours...**\n"
        f"*(Scan de tous les salons textuels de jeu, confessionnaux, duos et logs)*",
        ephemeral=True
    )

    for channel in guild.text_channels:
        est_salon_log = (channel.name.lower() == "log-deplacements")
        
        if not est_categorie_candidate(channel.category) and not est_salon_log:
            continue
        if channel.name.startswith("🔒arch-"):
            continue

        try:
            async for msg in channel.history(limit=limite_par_salon, oldest_first=False):
                if msg.author.bot and not est_salon_log:
                    continue

                contenu = msg.content.strip()
                if not contenu:
                    continue

                # 1. Message écrit PAR le candidat
                if msg.author.id == candidat.id:
                    messages_candidat.append(f"[#{channel.name}] {candidat.display_name}: {contenu}")

                # 2. Message écrit PAR UN AUTRE mais parlant DU candidat
                else:
                    contenu_clean = nettoyer_texte(contenu)
                    if (
                        nom_candidat_clean in contenu_clean 
                        or pseudo_global_clean in contenu_clean 
                        or mention_id in msg.content
                    ):
                        messages_sur_candidat.append(f"[#{channel.name}] {msg.author.display_name} sur {candidat.display_name}: {contenu}")

        except Exception:
            continue

    if not messages_candidat and not messages_sur_candidat:
        await interaction.followup.send(f"⚠️ Aucune donnée ou discussion trouvée pour {candidat.mention}.", ephemeral=True)
        return

    # Analyse IA
    rapport_bilan = await generer_bilan_candidat_ia(
        candidat_nom=candidat.display_name,
        messages_candidat=messages_candidat[:120],
        messages_sur_candidat=messages_sur_candidat[:120]
    )

    date_str = datetime.datetime.now(ZoneInfo("Europe/Paris")).strftime("%d/%m/%Y à %H:%M")
    embed = discord.Embed(
        title=f"📊 BILAN D'AVENTURE — {candidat.display_name.upper()}",
        description=rapport_bilan if len(rapport_bilan) <= 3900 else None,
        color=discord.Color.gold()
    )
    embed.set_thumbnail(url=candidat.display_avatar.url)
    embed.set_footer(text=f"Bilan Staff Officiel • Demandé par {interaction.user.display_name} • {date_str}")

    # Destination : le salon Bilan Candidats spécifié
    salon_dest = bot.get_channel(SALON_BILAN_CANDIDATS_ID) or interaction.channel

    if len(rapport_bilan) > 3900:
        await salon_dest.send(f"📊 **RAPPORT COMPLET — {candidat.mention}**")
        for chunk in decouper_texte_intelligent(rapport_bilan, limite=1900):
            await salon_dest.send(chunk)
            await asyncio.sleep(0.3)
    else:
        await salon_dest.send(embed=embed)

    await interaction.followup.send(
        f"✅ **Bilan généré avec succès !** Le rapport a été envoyé dans {salon_dest.mention}.",
        ephemeral=True
    )

# ========================================================
# 31. BILAN & AUDIT ORGANISATEUR (NOTE, CRITÈRES & BÊTISIER)
# ========================================================

async def generer_bilan_orga_ia(orga_nom: str, messages_orga: list[str], messages_sur_orga: list[str]) -> str:
    """Génère l'audit et le bilan complet d'un membre du staff sur le serveur Discord."""
    texte_dits = "\n".join(messages_orga) if messages_orga else "Aucun message direct trouvé."
    texte_sur_lui = "\n".join(messages_sur_orga) if messages_sur_orga else "Aucun message parlant de cet orga trouvé."

    prompt = (
        "Tu es le superviseur général, auditeur impartial et juge suprême d'une équipe d'organisation d'un jeu communautaire sur Discord.\n"
        f"🎯 MEMBRE DU STAFF ÉVALUÉ : **{orga_nom}**\n\n"
        "=== CE QUE L'ORGA A FAIT / DIT (SALONS STAFF, ÉPREUVES, ANNONCES, GESTION, DUOS) ===\n"
        f"{texte_dits[:20000]}\n\n"
        "=== CE QUE LES AUTRES (STAFF & CANDIDATS) ONT DIT SUR LUI ===\n"
        f"{texte_sur_lui[:20000]}\n\n"
        "DIRECTIVES D'ÉVALUATION DISCORD :\n"
        "1. Contexte 100% Discord : Animation de salons, gestion des bots/règles, présence en vocal/texte, arbitrage des litiges et écriture des épreuves.\n"
        "2. Ton : Juste, constructif, sans complaisance mais teinté d'humour bienveillant.\n\n"
        "STRUCTURE STRICTE DU RAPPORT ATTENDUE :\n\n"
        f"## 🏆 1. LA NOTE GLOBALE DU STAFF : [NOTE/10] — [TITRE ÉVOCATEUR]\n"
        "- Justification synthétique de la note en 2 phrases denses.\n\n"
        "## 📊 2. ÉVALUATION PAR CRITÈRES CLÉS\n"
        "- ⚖️ **Objectivité & Impartialité :** (Arbitrage neutre, gestion des drama, équité envers les tribus)\n"
        "- ⏱️ **Présence & Réactivité :** (Disponibilité lors des épreuves, tenue des délais, régularité sur le serveur)\n"
        "- 💡 **Apport Logistique & Créativité :** (Conception des jeux, gestion technique, animation de l'ambiance, idées apportées)\n\n"
        "## 🛠️ 3. BILAN DE COMPORTEMENT\n"
        "- 🟢 **Points forts / Masterclasses :** (2 bullet points sur ses réussites majeures)\n"
        "- 🔴 **Axes d'amélioration / Fails :** (2 bullet points sur ses retards, moments de flemme ou égarements)\n\n"
        "## 🤡 4. LE BÊTISIER DE L'ORGA (PERLES & MOMENTS LUNAIRES)\n"
        "- Relève 3 à 5 citations drôles, moments de panique en coulisses, messages incompréhensibles ou gaffes commises sur le serveur.\n\n"
        "Reste structuré, percutant et lisible."
    )

    try:
        response = await asyncio.to_thread(
            gemini_client.models.generate_content,
            model=MODEL_NAME,
            contents=prompt
        )
        return response.text.strip()
    except Exception as e:
        return f"❌ Erreur lors de l'analyse IA de l'orga : {e}"


@bot.tree.command(
    name="bilan_orga",
    description="Bilan complet d'un orga : Note sur 10, analyse des critères clés et bêtisier."
)
@app_commands.describe(
    orga="Le membre du staff à évaluer",
    limite_par_salon="Nombre de messages récents à scanner par salon (par défaut : 80)"
)
@app_commands.check(est_orga_ou_admin)
async def bilan_orga(
    interaction: discord.Interaction,
    orga: discord.Member,
    limite_par_salon: int = 80
):
    # ... (le reste de la fonction reste identique)
    await interaction.response.defer(ephemeral=True)
    guild = interaction.guild

    nom_orga_clean = nettoyer_texte(orga.display_name)
    pseudo_global_clean = nettoyer_texte(orga.name)
    mention_id = str(orga.id)

    messages_orga = []
    messages_sur_orga = []

    await interaction.followup.send(
        f"⏳ **Audit et collecte des actions de {orga.mention} en cours...**\n"
        f"*(Scan complet des salons staff, épreuves, gestion et salons de jeu)*",
        ephemeral=True
    )

    # Scan de tous les salons textuels (y compris catégories staff/organisation)
    for channel in guild.text_channels:
        if channel.name.startswith("🔒arch-"):
            continue

        try:
            async for msg in channel.history(limit=limite_par_salon, oldest_first=False):
                if msg.author.bot:
                    continue

                contenu = msg.content.strip()
                if not contenu:
                    continue

                # 1. Message écrit PAR l'orga
                if msg.author.id == orga.id:
                    messages_orga.append(f"[#{channel.name}] {orga.display_name}: {contenu}")

                # 2. Message écrit PAR UN AUTRE parlant de cet orga
                else:
                    contenu_clean = nettoyer_texte(contenu)
                    if (
                        nom_orga_clean in contenu_clean 
                        or pseudo_global_clean in contenu_clean 
                        or mention_id in msg.content
                    ):
                        messages_sur_orga.append(f"[#{channel.name}] {msg.author.display_name} sur {orga.display_name}: {contenu}")

        except Exception:
            continue

    if not messages_orga and not messages_sur_orga:
        await interaction.followup.send(f"⚠️ Aucune trace d'activité trouvée pour {orga.mention}.", ephemeral=True)
        return

    # Analyse Gemini
    rapport_orga = await generer_bilan_orga_ia(
        orga_nom=orga.display_name,
        messages_orga=messages_orga[:150],
        messages_sur_orga=messages_sur_orga[:150]
    )

    date_str = datetime.datetime.now(ZoneInfo("Europe/Paris")).strftime("%d/%m/%Y à %H:%M")
    embed = discord.Embed(
        title=f"🛠️ BILAN D'ORGANISATEUR — {orga.display_name.upper()}",
        description=rapport_orga if len(rapport_orga) <= 3900 else None,
        color=discord.Color.red()
    )
    embed.set_thumbnail(url=orga.display_avatar.url)
    embed.set_footer(text=f"Audit Staff Interne • Demandé par {interaction.user.display_name} • {date_str}")

    salon_dest = (
        bot.get_channel(SALON_BILAN_ORGAS_ID)
        or bot.get_channel(SALON_PRESENTATION_ORGAS_ID)
        or interaction.channel
    )

    if len(rapport_orga) > 3900:
        await salon_dest.send(f"🛠️ **AUDIT COMPLET DE L'ORGANISATEUR — {orga.mention}**")
        for chunk in decouper_texte_intelligent(rapport_orga, limite=1900):
            await salon_dest.send(chunk)
            await asyncio.sleep(0.3)
    else:
        await salon_dest.send(embed=embed)

    await interaction.followup.send(
        f"✅ **Bilan orga généré avec succès !** Le rapport a été transmis dans {salon_dest.mention}.",
        ephemeral=True
    )

# ========================================================
# 32. SALONS D'ANNONCES & FOCUS CANDIDAT (LECTURE SEULE)
# ========================================================

@bot.tree.command(
    name="creer_salon_annonces_groupe",
    description="Crée un salon textuel privé d'épreuve où les candidats choisis sont en lecture seule."
)
@app_commands.describe(
    nom_salon="Nom du salon (ex: annonces-epreuve-1, briefing-orientation)",
    candidat_1="1er candidat",
    candidat_2="2ème candidat",
    candidat_3="3ème candidat (optionnel)",
    candidat_4="4ème candidat (optionnel)",
    candidat_5="5ème candidat (optionnel)",
    candidat_6="6ème candidat (optionnel)",
    candidat_7="7ème candidat (optionnel)",
    candidat_8="8ème candidat (optionnel)",
    candidat_9="9ème candidat (optionnel)",
    candidat_10="10ème candidat (optionnel)"
)
@app_commands.check(est_orga_ou_admin)
async def creer_salon_annonces_groupe(
    interaction: discord.Interaction,
    nom_salon: str,
    candidat_1: discord.Member,
    candidat_2: discord.Member,
    candidat_3: discord.Member = None,
    candidat_4: discord.Member = None,
    candidat_5: discord.Member = None,
    candidat_6: discord.Member = None,
    candidat_7: discord.Member = None,
    candidat_8: discord.Member = None,
    candidat_9: discord.Member = None,
    candidat_10: discord.Member = None
):
    await interaction.response.defer(ephemeral=True)
    guild = interaction.guild

    categorie = guild.get_channel(CATEGORY_EPREUVE_ID)
    if not categorie or not isinstance(categorie, discord.CategoryChannel):
        await interaction.followup.send(f"❌ Catégorie Épreuves introuvable (ID: `{CATEGORY_EPREUVE_ID}`).", ephemeral=True)
        return

    participants = [c for c in [candidat_1, candidat_2, candidat_3, candidat_4, candidat_5, candidat_6, candidat_7, candidat_8, candidat_9, candidat_10] if c is not None]
    participants = list(set(participants))

    role_spectateurs = discord.utils.get(guild.roles, name=ROLE_SPECTATEURS_NAME)
    role_orgas = discord.utils.get(guild.roles, name=ROLE_ORGAS_NAME)

    overwrites = {
        guild.default_role: discord.PermissionOverwrite(view_channel=False, read_messages=False),
        guild.me: discord.PermissionOverwrite(view_channel=True, read_messages=True, send_messages=True)
    }

    perms_lecture_seule = discord.PermissionOverwrite(
        view_channel=True,
        read_messages=True,
        read_message_history=True,
        send_messages=False,
        send_messages_in_threads=False,
        create_public_threads=False,
        create_private_threads=False,
        add_reactions=False
    )

    for p in participants:
        r_perso = trouver_role_personnel(p)
        cible_perm = r_perso if r_perso else p
        overwrites[cible_perm] = perms_lecture_seule

    if role_spectateurs:
        overwrites[role_spectateurs] = get_spectateur_overwrites()

    if role_orgas:
        overwrites[role_orgas] = discord.PermissionOverwrite(
            view_channel=True, read_messages=True, read_message_history=True, send_messages=True
        )

    nom_salon_clean = formater_nom_salon(nom_salon)
    salon_cree = await guild.create_text_channel(
        name=f"📢・{nom_salon_clean}",
        category=categorie,
        overwrites=overwrites
    )

    mentions = ", ".join([p.mention for p in participants])
    await salon_cree.send(
        f"📢 **SALON D'ANNONCES & CONSIGNES**\n"
        f"Bienvenue {mentions}.\n"
        f"*(Ce salon est configuré en lecture seule pour les candidats)*"
    )

    await interaction.followup.send(
        f"✅ **Salon d'annonces créé :** {salon_cree.mention} dans **{categorie.name}**\n"
        f"👥 **Candidats en lecture seule ({len(participants)}) :** {mentions}",
        ephemeral=True
    )


@bot.tree.command(
    name="creer_salon_focus_candidat",
    description="Crée un salon d'épreuve où 1 candidat écrit et les autres sont en lecture seule."
)
@app_commands.describe(
    nom_salon="Nom du salon (ex: passage-lucas, epreuve-sarah)",
    candidat_actif="Le candidat qui A LE DROIT D'ÉCRIRE",
    observateur_1="1er candidat observateur (lecture seule)",
    observateur_2="2ème candidat observateur (optionnel)",
    observateur_3="3ème candidat observateur (optionnel)",
    observateur_4="4ème candidat observateur (optionnel)",
    observateur_5="5ème candidat observateur (optionnel)",
    observateur_6="6ème candidat observateur (optionnel)",
    observateur_7="7ème candidat observateur (optionnel)",
    observateur_8="8ème candidat observateur (optionnel)",
    observateur_9="9ème candidat observateur (optionnel)"
)
@app_commands.check(est_orga_ou_admin)
async def creer_salon_focus_candidat(
    interaction: discord.Interaction,
    nom_salon: str,
    candidat_actif: discord.Member,
    observateur_1: discord.Member,
    observateur_2: discord.Member = None,
    observateur_3: discord.Member = None,
    observateur_4: discord.Member = None,
    observateur_5: discord.Member = None,
    observateur_6: discord.Member = None,
    observateur_7: discord.Member = None,
    observateur_8: discord.Member = None,
    observateur_9: discord.Member = None
):
    await interaction.response.defer(ephemeral=True)
    guild = interaction.guild

    categorie = guild.get_channel(CATEGORY_EPREUVE_ID)
    if not categorie or not isinstance(categorie, discord.CategoryChannel):
        await interaction.followup.send(f"❌ Catégorie Épreuves introuvable (ID: `{CATEGORY_EPREUVE_ID}`).", ephemeral=True)
        return

    observateurs = [c for c in [observateur_1, observateur_2, observateur_3, observateur_4, observateur_5, observateur_6, observateur_7, observateur_8, observateur_9] if c is not None and c.id != candidat_actif.id]
    observateurs = list(set(observateurs))

    role_spectateurs = discord.utils.get(guild.roles, name=ROLE_SPECTATEURS_NAME)
    role_orgas = discord.utils.get(guild.roles, name=ROLE_ORGAS_NAME)

    overwrites = {
        guild.default_role: discord.PermissionOverwrite(view_channel=False, read_messages=False),
        guild.me: discord.PermissionOverwrite(view_channel=True, read_messages=True, send_messages=True)
    }

    # Candidat actif
    r_actif = trouver_role_personnel(candidat_actif)
    cible_actif = r_actif if r_actif else candidat_actif
    overwrites[cible_actif] = discord.PermissionOverwrite(
        view_channel=True,
        read_messages=True,
        read_message_history=True,
        send_messages=True
    )

    # Observateurs
    perms_lecture_seule = discord.PermissionOverwrite(
        view_channel=True,
        read_messages=True,
        read_message_history=True,
        send_messages=False,
        send_messages_in_threads=False,
        create_public_threads=False,
        create_private_threads=False,
        add_reactions=False
    )

    for obs in observateurs:
        r_obs = trouver_role_personnel(obs)
        cible_obs = r_obs if r_obs else obs
        overwrites[cible_obs] = perms_lecture_seule

    if role_spectateurs:
        overwrites[role_spectateurs] = get_spectateur_overwrites()

    if role_orgas:
        overwrites[role_orgas] = discord.PermissionOverwrite(
            view_channel=True, read_messages=True, read_message_history=True, send_messages=True
        )

    nom_salon_clean = formater_nom_salon(nom_salon)
    salon_cree = await guild.create_text_channel(
        name=f"🎯・{nom_salon_clean}",
        category=categorie,
        overwrites=overwrites
    )

    mentions_obs = ", ".join([o.mention for o in observateurs]) if observateurs else "*Aucun*"
    await salon_cree.send(
        f"🎯 **SALON ÉPREUVE — PASSAGE DE {candidat_actif.mention}**\n"
        f"✍️ **Candidat actif :** {candidat_actif.mention} *(peut écrire)*\n"
        f"👁️ **Observateurs :** {mentions_obs} *(lecture seule)*"
    )

    await interaction.followup.send(
        f"✅ **Salon focus créé :** {salon_cree.mention} dans **{categorie.name}**\n"
        f"✍️ **Écriture :** {candidat_actif.mention}\n"
        f"👁️ **Lecture seule ({len(observateurs)}) :** {mentions_obs}",
        ephemeral=True
    )

# ========================================================
# 33. MINUTEUR INTELLIGENT (AVEC TEMPS ADDITIONNEL & STOP)
# ========================================================

# Suivi des minuteurs actifs : {channel_id: {"task": asyncio.Task, "start_perf": float, "start_dt": datetime, "total_seconds": int}}
MINUTEURS_ACTIFS = {}


async def boucle_minuteur(channel: discord.TextChannel, total_seconds: int):
    """Gère le compte à rebours, bascule en temps additionnel puis alerte toutes les 2 min."""
    start_time = time.perf_counter()

    # 1. Alertes programmées pendant le temps réglementaire
    alertes_programmees = []

    # Alerte mi-temps (si l'épreuve dure au moins 60s)
    mi_temps = total_seconds // 2
    if mi_temps > 60:
        minutes_restantes = mi_temps // 60
        alertes_programmees.append((mi_temps, f"⏳ **MI-TEMPS ÉCOULÉE !** Il vous reste **{minutes_restantes} minute(s)**."))

    # Alerte 5 minutes restantes
    if total_seconds > 300:
        alertes_programmees.append((300, "⚠️ **ATTENTION :** Il ne reste plus que **5 minutes** !"))

    # Alertes dernière minute
    if total_seconds >= 60:
        alertes_programmees.append((60, "🚨 **DERNIÈRE MINUTE !** Plus que **60 secondes** !"))
    if total_seconds >= 30:
        alertes_programmees.append((30, "⏱️ **30 secondes restantes !**"))
    if total_seconds >= 10:
        alertes_programmees.append((10, "⚡ **10 secondes !**"))

    for s in [5, 4, 3, 2, 1]:
        if total_seconds >= s:
            alertes_programmees.append((s, f"🔥 **{s}...**"))

    alertes_programmees.sort(key=lambda x: x[0], reverse=True)

    try:
        # Déroulement du temps réglementaire
        for t_restant, texte_alerte in alertes_programmees:
            temps_ecoule = time.perf_counter() - start_time
            temps_a_attendre = (total_seconds - t_restant) - temps_ecoule

            if temps_a_attendre > 0:
                await asyncio.sleep(temps_a_attendre)
                await channel.send(texte_alerte)

        # Attente jusqu'à la fin exacte (0s)
        temps_restant_reglementaire = total_seconds - (time.perf_counter() - start_time)
        if temps_restant_reglementaire > 0:
            await asyncio.sleep(temps_restant_reglementaire)

        # 2. Passage en Temps Additionnel
        embed_extra = discord.Embed(
            title="⏱️ TEMPS IMPARTI ÉCOULÉ — TEMPS ADDITIONNEL !",
            description=(
                "🚨 **Le temps réglementaire est terminé !**\n\n"
                "Le chronomètre continue de tourner en **temps additionnel** jusqu'à ce que le staff utilise `/chrono_minuteur_stop`."
            ),
            color=discord.Color.orange()
        )
        await channel.send(embed=embed_extra)

        # 3. Boucle d'overtime : alerte toutes les 2 minutes
        minutes_extra = 0
        while True:
            await asyncio.sleep(120)
            minutes_extra += 2
            
            ecoule_total = time.perf_counter() - start_time
            min_totales = int(ecoule_total // 60)
            sec_totales = int(ecoule_total % 60)

            await channel.send(
                f"⏱️ **TEMPS ADDITIONNEL (+{minutes_extra} min)** — Chrono global : `{min_totales} min {sec_totales}s`"
            )

    except asyncio.CancelledError:
        pass
    finally:
        pass


@bot.tree.command(
    name="chrono_minuteur",
    description="Lance un minuteur avec alertes, temps additionnel automatique et suivi en direct."
)
@app_commands.describe(
    minutes="Durée initiale de l'épreuve en minutes (ex: 15, 20, 30)",
    epreuve="Optionnel : nom ou intitulé de l'épreuve",
    salon="Optionnel : salon ciblé (par défaut : salon actuel)"
)
@app_commands.check(est_orga_ou_admin)
async def chrono_minuteur(
    interaction: discord.Interaction,
    minutes: int,
    epreuve: str = "Épreuve",
    salon: discord.TextChannel = None
):
    channel = salon or interaction.channel

    if not isinstance(channel, discord.TextChannel):
        await interaction.response.send_message("❌ Le minuteur ne peut être lancé que dans un salon textuel.", ephemeral=True)
        return

    if minutes <= 0:
        await interaction.response.send_message("❌ La durée doit être supérieure à 0 minute.", ephemeral=True)
        return

    if channel.id in MINUTEURS_ACTIFS:
        await interaction.response.send_message(
            f"⚠️ Un minuteur est déjà en cours dans {channel.mention}. Utilise `/chrono_minuteur_stop` d'abord.",
            ephemeral=True
        )
        return

    total_seconds = minutes * 60
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    fin_timestamp = int((now_utc + datetime.timedelta(seconds=total_seconds)).timestamp())

    embed_start = discord.Embed(
        title="⏱️ TOP DÉPART DU MINUTEUR !",
        description=(
            f"🎯 **Épreuve :** {epreuve}\n"
            f"⏳ **Temps réglementaire :** `{minutes} minute(s)`\n\n"
            f"🏁 **Fin du temps imparti :** <t:{fin_timestamp}:R> *(à <t:{fin_timestamp}:T>)*\n\n"
            "*(Alertes à la mi-temps, à 5 min, décompte final, puis bascule automatique en temps additionnel)*"
        ),
        color=discord.Color.green()
    )
    embed_start.set_footer(text="Que le meilleur gagne !")

    task = asyncio.create_task(boucle_minuteur(channel, total_seconds))
    MINUTEURS_ACTIFS[channel.id] = {
        "task": task,
        "start_perf": time.perf_counter(),
        "start_dt": datetime.datetime.now(),
        "total_seconds": total_seconds
    }

    await interaction.response.send_message(f"✅ Minuteur de **{minutes} min** lancé dans {channel.mention}.", ephemeral=True)
    await channel.send(embed=embed_start)


@bot.tree.command(
    name="chrono_minuteur_stop",
    description="Arrête le minuteur/temps additionnel et valide le temps complet depuis le début."
)
@app_commands.describe(salon="Optionnel : salon où arrêter le minuteur (par défaut : salon actuel)")
@app_commands.check(est_orga_ou_admin)
async def chrono_minuteur_stop(interaction: discord.Interaction, salon: discord.TextChannel = None):
    channel = salon or interaction.channel

    if channel.id not in MINUTEURS_ACTIFS:
        await interaction.response.send_message(
            f"❌ Aucun minuteur actif dans {channel.mention}.",
            ephemeral=True
        )
        return

    minuteur = MINUTEURS_ACTIFS.pop(channel.id)
    minuteur["task"].cancel()

    # Calcul de la durée exacte
    duree_totale = time.perf_counter() - minuteur["start_perf"]
    temps_prevu = minuteur["total_seconds"]

    min_totales = int(duree_totale // 60)
    sec_totales = round(duree_totale % 60, 2)
    texte_total = f"{min_totales} min {sec_totales} s" if min_totales > 0 else f"{sec_totales} s"

    description_stop = (
        f"🛑 **L'épreuve est terminée !**\n\n"
        f"⏱️ **TEMPS TOTAL CUMULÉ :** `{texte_total}` *(Précision : {round(duree_totale, 2)}s)*\n"
        f"⏳ **Temps réglementaire prévu :** `{temps_prevu // 60} minute(s)`\n"
    )

    # Si le candidat a dépassé le temps imparti
    if duree_totale > temps_prevu:
        overtime_sec = duree_totale - temps_prevu
        min_over = int(overtime_sec // 60)
        sec_over = round(overtime_sec % 60, 2)
        texte_over = f"+{min_over} min {sec_over} s" if min_over > 0 else f"+{sec_over} s"
        description_stop += f"🚨 **Dépassement (Temps additionnel) :** `{texte_over}`\n"

    embed_stop = discord.Embed(
        title="🏁 MINUTEUR ARRÊTÉ — RÉSULTATS OFFICIELS",
        description=description_stop,
        color=discord.Color.gold()
    )
    embed_stop.set_footer(text=f"Arrêté par {interaction.user.display_name}")

    await channel.send(embed=embed_stop)
    await interaction.response.send_message(f"✅ Minuteur arrêté dans {channel.mention} (Temps total : `{texte_total}`).", ephemeral=True)

from collections import Counter, defaultdict

# Mots vides courants à ignorer pour ne garder que les mots significatifs
MOTS_VIDES_FR = {
    "le", "la", "les", "un", "une", "des", "du", "de", "d", "l", "au", "aux",
    "et", "ou", "mais", "donc", "car", "ni", "or", "si", "que", "qui", "quoi",
    "dont", "ou", "quand", "comment", "pourquoi", "est", "sont", "a", "ont",
    "ai", "as", "suis", "es", "etre", "avoir", "faire", "fait", "je", "tu",
    "il", "elle", "on", "nous", "vous", "ils", "elles", "me", "te", "se",
    "lui", "leur", "y", "en", "ce", "cet", "cette", "ces", "mon", "ton",
    "son", "ma", "ta", "sa", "mes", "tes", "ses", "notre", "votre", "nos",
    "vos", "pour", "dans", "sur", "par", "avec", "sans", "sous", "vers",
    "chez", "tout", "tous", "toute", "toutes", "plus", "moins", "tres",
    "bien", "aussi", "trop", "peu", "pas", "ne", "non", "oui", "ca", "cest",
    "c", "va", "vais", "vas", "vont", "meme", "comme", "alors", "apres", "avant"
}

@bot.tree.command(
    name="stats_mots_candidats",
    description="Top des mots les plus prononcés par les candidats avec la répartition exacte."
)
@app_commands.describe(
    top="Nombre de mots à afficher (par défaut : 10)",
    longueur_min="Taille minimale d'un mot (par défaut : 4 lettres)",
    role_equipe="Optionnel : filtrer uniquement une équipe"
)
@app_commands.check(est_orga_ou_admin)
async def stats_mots_candidats(
    interaction: discord.Interaction,
    top: int = 10,
    longueur_min: int = 4,
    role_equipe: discord.Role = None
):
    await interaction.response.defer(ephemeral=True)
    guild = interaction.guild

    role_spectateurs = discord.utils.get(guild.roles, name=ROLE_SPECTATEURS_NAME)
    role_orgas = discord.utils.get(guild.roles, name=ROLE_ORGAS_NAME)

    candidats_ids = set()
    noms_candidats = {}

    # 1. Identification des candidats
    async for member in guild.fetch_members(limit=None):
        if member.bot:
            continue
        if role_equipe and role_equipe not in member.roles:
            continue
        if role_orgas and role_orgas in member.roles:
            continue
        if role_spectateurs and role_spectateurs in member.roles and not role_equipe:
            continue

        candidats_ids.add(member.id)
        noms_candidats[member.id] = member.display_name

    if not candidats_ids:
        await interaction.followup.send("❌ Aucun candidat trouvé pour l'analyse.", ephemeral=True)
        return

    await interaction.followup.send(
        f"⏳ **Analyse lexicale en cours sur {len(candidats_ids)} candidat(s)...**",
        ephemeral=True
    )

    # 2. Collecte & Comptage des mots
    compteur_global = Counter()
    auteurs_par_mot = defaultdict(lambda: Counter())

    for channel in guild.text_channels:
        est_salon_log = (channel.name.lower() == "log-deplacements")
        if not est_categorie_candidate(channel.category) and not est_salon_log:
            continue
        if channel.name.startswith("🔒arch-"):
            continue

        try:
            async for msg in channel.history(limit=500, oldest_first=False):
                if msg.author.id in candidats_ids and msg.content.strip():
                    # Nettoyage : retire ponctuation, liens et accents
                    texte_propre = re.sub(r'https?://\S+', '', msg.content)
                    texte_propre = nettoyer_texte(texte_propre)
                    
                    mots = texte_propre.split()
                    for m in mots:
                        if len(m) >= longueur_min and m not in MOTS_VIDES_FR and not m.isdigit():
                            compteur_global[m] += 1
                            auteurs_par_mot[m][msg.author.id] += 1
        except Exception:
            continue

    if not compteur_global:
        await interaction.followup.send("⚠️ Aucun mot significatif trouvé dans les salons analysés.", ephemeral=True)
        return

    # 3. Formatage des résultats
    top_mots = compteur_global.most_common(min(top, 25))
    lignes = []

    for rank, (mot, total) in enumerate(top_mots, 1):
        # Récupération des plus gros utilisateurs de ce mot
        auteurs = auteurs_par_mot[mot].most_common(3)
        details_auteurs = ", ".join([f"**{noms_candidats.get(uid, 'Inconnu')}** ({c})" for uid, c in auteurs])

        medaille = "🥇" if rank == 1 else ("🥈" if rank == 2 else ("🥉" if rank == 3 else f"`#{rank}`"))
        lignes.append(
            f"{medaille} **{mot.upper()}** — **{total} fois**\n"
            f"   └ 👤 *Utilisé par :* {details_auteurs}"
        )

    embed = discord.Embed(
        title="📊 TOP DES MOTS LES PLUS PRONONCÉS",
        description="\n\n".join(lignes),
        color=discord.Color.purple()
    )
    if role_equipe:
        embed.set_author(name=f"Filtre : {role_equipe.name}")
    embed.set_footer(text=f"Mots d'au moins {longueur_min} lettres • Stop-words exclus")

    await interaction.followup.send(embed=embed, ephemeral=True)

@bot.tree.command(
    name="chercher_mot_candidats",
    description="Recherche un mot précis chez les candidats et affiche publiquement le classement."
)
@app_commands.describe(
    mot="Le mot ou l'expression exacte à rechercher (ex: alliance, trahison, vote)",
    role_equipe="Optionnel : filtrer uniquement les candidats d'une équipe"
)
@app_commands.check(est_orga_ou_admin)
async def chercher_mot_candidats(
    interaction: discord.Interaction,
    mot: str,
    role_equipe: discord.Role = None
):
    # ephemeral=False pour que la réponse finale soit visible par tout le monde sur le salon
    await interaction.response.defer(ephemeral=False)
    guild = interaction.guild

    mot_recherche_clean = nettoyer_texte(mot)
    if not mot_recherche_clean:
        await interaction.followup.send("❌ Veuillez spécifier un mot valide.", ephemeral=True)
        return

    role_spectateurs = discord.utils.get(guild.roles, name=ROLE_SPECTATEURS_NAME)
    role_orgas = discord.utils.get(guild.roles, name=ROLE_ORGAS_NAME)

    candidats_ids = set()
    noms_candidats = {}

    # 1. Récupération des candidats
    async for member in guild.fetch_members(limit=None):
        if member.bot:
            continue
        if role_equipe and role_equipe not in member.roles:
            continue
        if role_orgas and role_orgas in member.roles:
            continue
        if role_spectateurs and role_spectateurs in member.roles and not role_equipe:
            continue

        candidats_ids.add(member.id)
        noms_candidats[member.id] = {
            "nom": member.display_name,
            "mention": member.mention,
            "count": 0
        }

    if not candidats_ids:
        await interaction.followup.send("❌ Aucun candidat trouvé pour cette analyse.", ephemeral=True)
        return

    total_occurrences = 0

    # Pattern regex pour cibler le mot exact (évite les faux positifs au milieu d'un autre mot)
    pattern = re.compile(rf'\b{re.escape(mot_recherche_clean)}\b', re.IGNORECASE)

    # 2. Scan des salons de jeu
    for channel in guild.text_channels:
        est_salon_log = (channel.name.lower() == "log-deplacements")
        if not est_categorie_candidate(channel.category) and not est_salon_log:
            continue
        if channel.name.startswith("🔒arch-"):
            continue

        try:
            async for msg in channel.history(limit=500, oldest_first=False):
                if msg.author.id in candidats_ids and msg.content.strip():
                    texte_propre = nettoyer_texte(msg.content)
                    occurrences = len(pattern.findall(texte_propre))
                    
                    if occurrences > 0:
                        noms_candidats[msg.author.id]["count"] += occurrences
                        total_occurrences += occurrences
        except Exception:
            continue

    # 3. Tri et mise en page du classement
    candidats_actifs = [c for c in noms_candidats.values() if c["count"] > 0]
    candidats_actifs.sort(key=lambda x: x["count"], reverse=True)

    if total_occurrences == 0:
        embed_vide = discord.Embed(
            title=f"🔍 RECHERCHE : « {mot.upper()} »",
            description=f"Le mot **« {mot} »** n'a **jamais été prononcé** par les candidats dans les salons de jeu.",
            color=discord.Color.dark_grey()
        )
        await interaction.followup.send(embed=embed_vide)
        return

    lignes_resultats = []
    for i, c in enumerate(candidats_actifs, 1):
        icone = "🥇" if i == 1 else ("🥈" if i == 2 else ("🥉" if i == 3 else f"`#{i}`"))
        lignes_resultats.append(f"{icone} **{c['nom']}** ({c['mention']}) : **{c['count']}** fois")

    description = (
        f"🎯 **Mot recherché :** `« {mot} »`\n"
        f"💬 **Occurrences totales :** **{total_occurrences} fois**\n"
        f"👥 **Candidats l'ayant prononcé :** `{len(candidats_actifs)}/{len(candidats_ids)}`\n"
    )
    if role_equipe:
        description += f"🛡️ **Équipe :** {role_equipe.mention}\n"

    description += "\n━━━━━━━━━━━━━━━━━━━━━━\n\n" + "\n".join(lignes_resultats)

    embed = discord.Embed(
        title=f"🔍 CLASSEMENT DU MOT : « {mot.upper()} »",
        description=description if len(description) <= 3900 else description[:3900] + "\n...",
        color=discord.Color.gold()
    )
    embed.set_footer(text=f"Recherche effectuée par {interaction.user.display_name} • Salons de jeu scannés")

    # Envoi public sur le salon
    await interaction.followup.send(embed=embed)

async def decoder_charabia_ia(nom_membre: str, texte_brut: str) -> str:
    """Traduit une phrase incompréhensible avec humour, emphase et second degré."""
    prompt = (
        "Tu es un linguiste d'élite, anthropologue du futur et expert en déchiffrage de dialectes cosmiques.\n"
        f"Un utilisateur sur Discord nommé **{nom_membre}** vient d'envoyer ce message lunaire / difficile à comprendre :\n"
        f"\"\"\"{texte_brut}\"\"\"\n\n"
        "TON RÔLE :\n"
        "Rédige une TRADUCTION / EXPLICATION HILARANTE de ce qu'il a voulu dire en français intelligible.\n\n"
        "DIRECTIVES D'HUMOUR :\n"
        "1. SECOND DEGRÉ & BIENVEILLANCE : C'est du chambrage amical entre potes sur Discord.\n"
        "2. FORME : Structure ta réponse de façon courte et rythmée (2 à 3 lignes max) :\n"
        "   - 🗣️ **Traduction littérale :** (Ce que son cerveau a tenté d'exprimer avec des mots humains)\n"
        "   - 🔬 **Analyse sémiotique :** (Pourquoi c'est sorti de façon aussi chaotique ou obscure)\n"
        "3. Renvoie UNIQUEMENT le texte formaté, sans formule de politesse."
    )

    try:
        response = await asyncio.to_thread(
            gemini_client.models.generate_content,
            model=MODEL_NAME,
            contents=prompt
        )
        return response.text.strip()
    except Exception as e:
        return f"🗣️ **Traduction d'urgence :** Le message est tellement cryptique que même les serveurs quantiques ont planté ({e})."

# ========================================================
# 34. COMMANDES DU DÉCODEUR / TRADUCTEUR HUMORISTIQUE
# ========================================================

@bot.tree.command(
    name="lancer_decodeur",
    description="Active la traduction automatique humoristique à chaque message d'un membre."
)
@app_commands.describe(
    cible="Le spectateur ou membre qui parle en dialecte alien",
    salon="Optionnel : salon surveillé (par défaut : salon actuel)"
)
@app_commands.check(est_orga_ou_admin)
async def lancer_decodeur(
    interaction: discord.Interaction,
    cible: discord.Member,
    salon: discord.TextChannel = None
):
    channel = salon or interaction.channel

    if not isinstance(channel, discord.TextChannel):
        await interaction.response.send_message("❌ Cette commande ne fonctionne que dans un salon textuel.", ephemeral=True)
        return

    SESSIONS_DECODEUR[channel.id] = {
        "user_id": cible.id,
        "nom": cible.display_name
    }

    embed_activation = discord.Embed(
        title="🌐 DÉCODEUR UNIVERSEL ACTIVÉ !",
        description=(
            f"📡 **Cible verrouillée :** {cible.mention}\n\n"
            "Chacune de ses interventions dans ce salon sera désormais traduite et explicitée "
            "en direct par le laboratoire linguistique officiel.\n\n"
            "*(Pour désactiver : `/arreter_decodeur`)*"
        ),
        color=discord.Color.teal()
    )
    await channel.send(embed=embed_activation)
    await interaction.response.send_message(f"✅ Décodeur activé sur {cible.mention} dans {channel.mention}.", ephemeral=True)


@bot.tree.command(
    name="arreter_decodeur",
    description="Désactive la traduction automatique pour ce salon."
)
@app_commands.describe(salon="Optionnel : salon à libérer (par défaut : salon actuel)")
@app_commands.check(est_orga_ou_admin)
async def arreter_decodeur(interaction: discord.Interaction, salon: discord.TextChannel = None):
    channel = salon or interaction.channel

    if channel.id in SESSIONS_DECODEUR:
        cible = SESSIONS_DECODEUR.pop(channel.id)
        await channel.send(f"🔌 **Décodeur universel désactivé.** {cible['nom']} peut à nouveau s'exprimer sans filtre.")
        await interaction.response.send_message(f"✅ Décodeur désactivé dans {channel.mention}.", ephemeral=True)
    else:
        await interaction.response.send_message(f"ℹ️ Aucun décodeur n'est actif dans {channel.mention}.", ephemeral=True)


# ========================================================
# 35. GÉNÉRATEUR DE FAUSSE UNE DE JOURNAL (STYLE L'ÉQUIPE)
# ========================================================

async def extraire_articles_une_ia(transcriptions: str) -> dict:
    """Demande à Gemini de structurer les gros titres satiriques du journal."""
    prompt = (
        "Tu es le rédacteur en chef satirique d'un grand journal sportif (type L'Équipe / Le Gorafi) qui couvre une aventure Discord.\n"
        "Voici les échanges et événements de la journée sur le serveur :\n"
        f"\"\"\"{transcriptions[:25000]}\"\"\"\n\n"
        "Rédige le contenu pour la UNE DU JOURNAL du jour avec ironie, punchlines et second degré.\n\n"
        "FORMAT DE RÉPONSE OBLIGATOIRE (STRICT SANS INTRO) :\n"
        "TITRE_PRINCIPAL: <Gros titre en 3 à 6 mots percutants>\n"
        "SOUS_TITRE_PRINCIPAL: <Texte explicatif du gros événement du jour en 2 phrases>\n"
        "CANDIDAT_PRINCIPAL: <Prénom du joueur au centre de l'événement principal>\n"
        "ENCART_1_CATEGORIE: <Catégorie en 1 mot, ex: VENGEANCE, INTERNET, REBONDISSEMENT>\n"
        "ENCART_1_TITRE: <Citation ou titre drôle en 1 phrase>\n"
        "ENCART_1_CANDIDAT: <Prénom du candidat concerné>\n"
        "ENCART_2_CATEGORIE: <Catégorie en 1 mot, ex: DÉBATS, STRATÉGIE, DINGUERIE>\n"
        "ENCART_2_TITRE: <Citation ou titre drôle en 1 phrase>\n"
        "ENCART_2_CANDIDAT: <Prénom du candidat concerné>\n"
        "ENCART_3_CATEGORIE: <Catégorie en 1 mot, ex: ANIMATEURS, COULISSES, LE SAVIEZ-VOUS>\n"
        "ENCART_3_TITRE: <Citation ou fail de l'orga ou punchline spectateur>\n"
        "ENCART_3_CANDIDAT: <Prénom de la personne concernée>"
    )

    try:
        response = await asyncio.to_thread(
            gemini_client.models.generate_content,
            model=MODEL_NAME,
            contents=prompt
        )
        texte = response.text.strip()

        data = {}
        for ligne in texte.split("\n"):
            if ":" in ligne:
                cle, val = ligne.split(":", 1)
                data[cle.strip()] = val.strip()

        return data
    except Exception as e:
        print(f"Erreur extraction Une IA : {e}")
        return {
            "TITRE_PRINCIPAL": "C'EST ENCORE LOUPE !",
            "SOUS_TITRE_PRINCIPAL": "Une journée pleine de rebondissements et de mauvaises décisions sur le serveur.",
            "CANDIDAT_PRINCIPAL": "Aventurier",
            "ENCART_1_CATEGORIE": "RUMEURS",
            "ENCART_1_TITRE": "« Je pensais que mon alliance était solide... »",
            "ENCART_1_CANDIDAT": "Candidat",
            "ENCART_2_CATEGORIE": "PERLE",
            "ENCART_2_TITRE": "« Si je sors ce soir, je porte plainte contre le bot. »",
            "ENCART_2_CANDIDAT": "Candidat",
            "ENCART_3_CATEGORIE": "STAFF",
            "ENCART_3_TITRE": "« L'épreuve était trop facile, on va sévir demain. »",
            "ENCART_3_CANDIDAT": "Orga"
        }


def creer_image_une(donnees_une: dict, photos_candidats: dict) -> io.BytesIO:
    largeur, hauteur = 900, 1300
    fond = Image.new("RGB", (largeur, hauteur), color="#FFFFFF")
    draw = ImageDraw.Draw(fond)

    # 1. Chargement des polices téléchargées
    try:
        font_logo = ImageFont.truetype("fonts/Anton-Regular.ttf", 62)
        font_gros_titre = ImageFont.truetype("fonts/Anton-Regular.ttf", 46)
        font_rubrique = ImageFont.truetype("fonts/Roboto-Bold.ttf", 16)
        font_nom_gras = ImageFont.truetype("fonts/Roboto-Bold.ttf", 15)
        font_texte = ImageFont.truetype("fonts/Roboto-Regular.ttf", 14)
        font_st = ImageFont.truetype("fonts/Roboto-Bold.ttf", 17)
        font_petit = ImageFont.truetype("fonts/Roboto-Regular.ttf", 11)
    except Exception:
        font_logo = font_gros_titre = font_rubrique = font_nom_gras = font_texte = font_st = font_petit = ImageFont.load_default()

    # 2. Bandeau supérieur (En-tête & Date)
    draw.rectangle([(0, 0), (largeur, 24)], fill="#F0F0F0")
    draw.text((15, 5), "N° 24 566 • 50 KOH • ÉDITION OFFICIELLE", fill="#444444", font=font_petit)
    date_str = datetime.datetime.now(ZoneInfo("Europe/Paris")).strftime("%A %d %B %Y").upper()
    draw.text((largeur - 260, 5), date_str, fill="#444444", font=font_petit)

    # 3. Logo L'ÉQUIPE (Rouge) & Slogan
    draw.rectangle([(15, 32), (280, 98)], fill="#E30613")
    draw.text((25, 28), "L'ÉQUIPE", fill="#FFFFFF", font=font_logo)
    draw.text((295, 48), "LE QUOTIDIEN DU SERVEUR ET DE LA STRATÉGIE", fill="#222222", font=font_rubrique)
    draw.text((295, 72), "www.discord-game.fr", fill="#777777", font=font_petit)
    draw.line([(0, 108), (largeur, 108)], fill="#000000", width=2)

    # 4. Encarts supérieurs (Gauche & Droite)
    # Encart Haut Gauche (1)
    cat1 = donnees_une.get("ENCART_1_CATEGORIE", "VENGEANCE").upper()
    tit1 = donnees_une.get("ENCART_1_TITRE", "")
    cand1 = donnees_une.get("ENCART_1_CANDIDAT", "")
    
    draw.text((15, 118), f"🔴 {cat1}", fill="#E30613", font=font_rubrique)
    draw.text((15, 138), f"{cand1} :", fill="#000000", font=font_nom_gras)
    
    y_t1 = 158
    for ligne in textwrap.wrap(tit1, width=32)[:3]:
        draw.text((15, y_t1), ligne, fill="#222222", font=font_texte)
        y_t1 += 18

    if cand1 in photos_candidats:
        fond.paste(photos_candidats[cand1].resize((85, 85)), (310, 118))

    draw.line([(415, 112), (415, 218)], fill="#DDDDDD", width=1)

    # Encart Haut Droite (2)
    cat2 = donnees_une.get("ENCART_2_CATEGORIE", "INTERNET").upper()
    tit2 = donnees_une.get("ENCART_2_TITRE", "")
    cand2 = donnees_une.get("ENCART_2_CANDIDAT", "")
    
    draw.text((430, 118), f"🔴 {cat2}", fill="#E30613", font=font_rubrique)
    draw.text((430, 138), f"{cand2} :", fill="#000000", font=font_nom_gras)
    
    y_t2 = 158
    for ligne in textwrap.wrap(tit2, width=38)[:3]:
        draw.text((430, y_t2), ligne, fill="#222222", font=font_texte)
        y_t2 += 18

    if cand2 in photos_candidats:
        fond.paste(photos_candidats[cand2].resize((85, 85)), (795, 118))

    draw.line([(0, 222), (largeur, 222)], fill="#000000", width=2)

    # 5. Zone Centrale Gauche (Grande Photo + Gros Titre)
    cand_p = donnees_une.get("CANDIDAT_PRINCIPAL", "")
    if cand_p in photos_candidats:
        fond.paste(photos_candidats[cand_p].resize((580, 480)), (15, 232))
    else:
        draw.rectangle([(15, 232), (595, 712)], fill="#EAEAEA", outline="#CCCCCC")
        draw.text((180, 450), "PHOTO À LA UNE", fill="#888888", font=font_gros_titre)

    titre_p = donnees_une.get("TITRE_PRINCIPAL", "C'EST ENCORE LOUPE !").upper()
    draw.text((15, 725), titre_p, fill="#000000", font=font_gros_titre)

    sous_titre = donnees_une.get("SOUS_TITRE_PRINCIPAL", "")
    y_st = 785
    for ligne in textwrap.wrap(sous_titre, width=55)[:4]:
        draw.text((15, y_st), ligne, fill="#222222", font=font_st)
        y_st += 22

    # 6. Colonne de Droite (Articles secondaires)
    draw.line([(610, 226), (610, 920)], fill="#DDDDDD", width=1)

    # Article droite 1 (Gastronomie / Ravitaillement)
    draw.text((625, 232), "GASTRONOMIE", fill="#E30613", font=font_rubrique)
    y_g = 256
    for ligne in textwrap.wrap("Le chef du camp a été surpris en train de cacher des rations avant l'épreuve.", width=28):
        draw.text((625, y_g), ligne, fill="#222222", font=font_texte)
        y_g += 18

    draw.line([(625, y_g + 12), (885, y_g + 12)], fill="#EEEEEE", width=1)

    # Article droite 2 / Encart 3
    cat3 = donnees_une.get("ENCART_3_CATEGORIE", "FIN DE SOIRÉE").upper()
    tit3 = donnees_une.get("ENCART_3_TITRE", "")
    cand3 = donnees_une.get("ENCART_3_CANDIDAT", "")
    
    y_e3 = y_g + 26
    draw.text((625, y_e3), cat3, fill="#E30613", font=font_rubrique)
    draw.text((625, y_e3 + 22), f"{cand3} :", fill="#000000", font=font_nom_gras)
    
    y_txt3 = y_e3 + 44
    for ligne in textwrap.wrap(tit3, width=28)[:4]:
        draw.text((625, y_txt3), ligne, fill="#222222", font=font_texte)
        y_txt3 += 18

    if cand3 in photos_candidats:
        fond.paste(photos_candidats[cand3].resize((240, 240)), (625, y_txt3 + 15))

    # 7. Bandeau Inférieur (Staff & Coulisses)
    draw.line([(0, 930), (largeur, 930)], fill="#000000", width=3)
    draw.rectangle([(0, 935), (largeur, 965)], fill="#F8F8F8")
    draw.text((15, 940), "🎙️ DANS LES COULISSES DE L'ORGANISATION", fill="#000000", font=font_rubrique)

    draw.text((15, 980), "Arbitrage & Staff :", fill="#E30613", font=font_nom_gras)
    draw.text((15, 1005), "« Aucun favoritisme constaté, mais les décisions du jury restent irrévocables. »", fill="#222222", font=font_texte)
    draw.text((15, 1030), "Les bilans complets et statistiques sont disponibles sur les salons dédiés.", fill="#666666", font=font_petit)

    # 8. Export image en mémoire
    buffer = io.BytesIO()
    fond.save(buffer, format="JPEG", quality=95)
    buffer.seek(0)
    return buffer

@bot.tree.command(
    name="generer_une_journal",
    description="Génère la Une satirique du journal L'Équipe avec les moments forts du jour."
)
@app_commands.describe(
    salon_destination="Optionnel : salon où publier la Une (par défaut : salon actuel)",
    salon_photos="Optionnel : salon contenant les photos de présentation des candidats"
)
@app_commands.check(est_orga_ou_admin)
async def generer_une_journal(
    interaction: discord.Interaction,
    salon_destination: discord.TextChannel = None,
    salon_photos: discord.abc.GuildChannel = None
):
    await interaction.response.defer(ephemeral=True)
    guild = interaction.guild
    dest_ch = salon_destination or interaction.channel

    # 1. Collecte des discussions de la journée pour l'IA
    paris_tz = ZoneInfo("Europe/Paris")
    maintenant_paris = datetime.datetime.now(paris_tz)
    debut_jour = maintenant_paris.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(datetime.timezone.utc)

    transcripts = []
    for ch in guild.text_channels:
        if est_categorie_candidate(ch.category):
            async for msg in ch.history(limit=60, after=debut_jour, oldest_first=False):
                if not msg.author.bot and msg.content.strip():
                    transcripts.append(f"{msg.author.display_name}: {msg.content.strip()}")

    if not transcripts:
        await interaction.followup.send("❌ Pas assez d'activité aujourd'hui pour générer la Une.", ephemeral=True)
        return

    await interaction.followup.send("⏳ **Rédaction des articles et mise en page du journal en cours...**", ephemeral=True)

    # 2. Extraction des articles via Gemini
    donnees_une = await extraire_articles_une_ia("\n".join(transcripts))

    # 3. Récupération des photos de profil / présentation des candidats
    photos_candidats = {}
    async with aiohttp.ClientSession() as session:
        for member in guild.members:
            if not member.bot:
                try:
                    async with session.get(member.display_avatar.url) as resp:
                        if resp.status == 200:
                            img_bytes = await resp.read()
                            img_p = Image.open(io.BytesIO(img_bytes)).convert("RGB")
                            photos_candidats[member.display_name] = img_p
                            # Clé simplifiée (prénom seul)
                            prenom = member.display_name.split()[0]
                            photos_candidats[prenom] = img_p
                except Exception:
                    pass

    # 4. Dessin de l'image de la Une
    image_une_bytes = creer_image_une(donnees_une, photos_candidats)
    discord_file = discord.File(image_une_bytes, filename="une_lequipe_journal.jpg")

    date_str = maintenant_paris.strftime("%d/%m/%Y")
    await dest_ch.send(
        content=f"📰 **L'ÉQUIPE DU SERVEUR — ÉDITION DU {date_str}**\n*(Disponible en kiosque dès maintenant)*",
        file=discord_file
    )

    await interaction.followup.send(f"✅ **Une du journal publiée avec succès dans {dest_ch.mention} !**", ephemeral=True)

# ========================================================
# 36. TRANSCRIPTION ET RÉSUMÉ DE VOCAL À LA DEMANDE (CLIC DROIT)
# ========================================================

async def transcrire_audio_ia(audio_bytes: bytes, mime_type: str, auteur_nom: str) -> str:
    """Demande à Gemini de transcrire mot à mot et de résumer l'audio."""
    prompt = (
        f"Tu es l'assistant d'organisation d'un jeu de stratégie sur Discord.\n"
        f"Voici un message vocal envoyé par le candidat **{auteur_nom}**.\n\n"
        "MISSIONS :\n"
        "1. Transcris fidèlement les propos énoncés dans le vocal.\n"
        "2. Rédige un résumé rapide des intentions, stratégies, alliances ou infos clés divulguées.\n\n"
        "FORMAT DE RÉPONSE STRICT :\n"
        "### 📝 Transcription intégrale :\n"
        "[Texte retranscrit]\n\n"
        "### 🎯 Analyse & Points clés :\n"
        "- [Point 1]\n"
        "- [Point 2]"
    )

    contenus = [
        prompt,
        genai.types.Part.from_bytes(data=audio_bytes, mime_type=mime_type)
    ]

    try:
        response = await asyncio.to_thread(
            gemini_client.models.generate_content,
            model=MODEL_NAME,
            contents=contenus
        )
        return response.text.strip()
    except Exception as e:
        return f"❌ Erreur lors de l'analyse IA de l'audio : {e}"

def est_orga_ou_admin_ou_spec(interaction: discord.Interaction) -> bool:
    """Vérifie si l'utilisateur possède le rôle Orga, Admin ou Spectateur, ou s'il a la permission Administrateur."""
    if not interaction.guild:
        return False

    # Permissions administrateur serveur Discord
    if interaction.user.guild_permissions.administrator:
        return True

    # Noms ou IDs des rôles autorisés (à adapter selon les noms exacts sur ton serveur)
    ROLES_AUTORISES = {"Orga", "Organisateur", "Admin", "Spectateur", "Spectateurs", "Staff"}

    # Vérification par nom de rôle
    noms_roles_utilisateur = {role.name for role in interaction.user.roles}
    if not noms_roles_utilisateur.isdisjoint(ROLES_AUTORISES):
        return True

    # Alternative : Vérification par ID de rôle si tu préfères utiliser les IDs
    # IDS_ROLES_AUTORISES = {123456789012345678, 234567890123456789}
    # ids_roles_utilisateur = {role.id for role in interaction.user.roles}
    # if not ids_roles_utilisateur.isdisjoint(IDS_ROLES_AUTORISES):
    #     return True

    return False
    
@bot.tree.context_menu(name="Transcrire le vocal")
@app_commands.check(est_orga_ou_admin_ou_spec)
async def transcrire_vocal_menu(interaction: discord.Interaction, message: discord.Message):
    """Commande Clic Droit -> Applications -> Transcrire le vocal (Éphémère)."""
    await interaction.response.defer(ephemeral=True)

    # 1. Vérification si le message contient un fichier audio
    piece_audio = None
    extensions_valides = [".ogg", ".mp3", ".wav", ".m4a"]
    
    if message.attachments:
        for att in message.attachments:
            if any(att.filename.lower().endswith(ext) for ext in extensions_valides):
                piece_audio = att
                break

    if not piece_audio:
        await interaction.followup.send(
            "❌ Ce message ne contient aucune note vocale ou fichier audio valide.",
            ephemeral=True
        )
        return

    # 2. Téléchargement de l'audio en mémoire
    try:
        audio_bytes = await piece_audio.read()
    except Exception as e:
        await interaction.followup.send(f"❌ Impossible de télécharger le fichier audio : {e}", ephemeral=True)
        return

    mime = piece_audio.content_type or "audio/ogg"
    auteur = message.author.display_name

    # 3. Traitement Gemini
    rapport = await transcrire_audio_ia(audio_bytes, mime, auteur)

    # 4. Envoi de l'embed éphémère
    embed = discord.Embed(
        title=f"🎙️ ANALYSE VOCALE — {auteur.upper()}",
        description=rapport if len(rapport) <= 3900 else rapport[:3900] + "\n...",
        color=discord.Color.teal()
    )
    embed.set_footer(text="Visible uniquement par toi • Confidentiel Staff")

    await interaction.followup.send(embed=embed, ephemeral=True)

# ========================================================
# 37. RÉSUMÉ DES X DERNIERS VOCAUX DU SALON (ÉPHÉMÈRE)
# ========================================================

async def synthetiser_multiples_vocaux_ia(pieces_audio: list[dict], nom_salon: str) -> str:
    """Envoie une liste d'audios avec leur contexte à Gemini pour synthèse globale."""
    prompt = (
        "Tu es l'analyste stratégique officiel d'un jeu communautaire sur Discord.\n"
        f"Voici les {len(pieces_audio)} dernières notes vocales envoyées dans le salon #{nom_salon}.\n\n"
        "MISSIONS :\n"
        "1. Identifie ce qui se dit dans chaque note vocale (qui parle et quel est le message principal).\n"
        "2. Rédige une SYNTHÈSE GLOBALE des intentions, des plans de vote, des alliances ou des non-dits.\n"
        "3. Détecte le ton (confiance, hésitation, panique, mensonge flagrant, colère).\n\n"
        "STRUCTURE DE RÉPONSE STRICTE :\n"
        "## 🎙️ SYNTHÈSE GLOBALE DES ÉCHANGES VOCAUX\n"
        "[Résumé fluide en 2-3 phrases de la dynamique générale de ces vocaux]\n\n"
        "## 📋 DÉTAIL PAR VOCAL (CHRONOLOGIQUE)\n"
    )

    contenus_payload = [prompt]

    for item in pieces_audio:
        tag = (
            f"\n--- VOCAL #{item['index']} ---\n"
            f"Auteur : {item['auteur']}\n"
            f"Heure  : {item['heure']}\n"
            f"Fichier: {item['nom_fichier']}\n"
        )
        contenus_payload.append(tag)
        contenus_payload.append(
            genai.types.Part.from_bytes(data=item["bytes"], mime_type=item["mime"])
        )

    contenus_payload.append(
        "\n\nPour chaque vocal ci-dessus, dresse :\n"
        "- **[Auteur] ([Heure]) :** [Ce qu'il dit] *(Ton/Posture : [ton])*."
    )

    try:
        response = await asyncio.to_thread(
            gemini_client.models.generate_content,
            model=MODEL_NAME,
            contents=contenus_payload
        )
        return response.text.strip()
    except Exception as e:
        return f"❌ Erreur lors de l'analyse IA des vocaux : {e}"


@bot.tree.command(
    name="resumer_vocaux",
    description="Résume les X dernières notes vocales d'un salon (100% éphémère / visible par toi seul)."
)
@app_commands.describe(
    nombre_vocaux="Nombre de notes vocales récentes à analyser (ex: 3, 5, 10 - défaut : 5)",
    salon="Optionnel : salon à scanner (par défaut : salon actuel)"
)
@app_commands.check(est_orga_ou_admin_ou_spec)
async def resumer_vocaux(
    interaction: discord.Interaction,
    nombre_vocaux: int = 5,
    salon: discord.TextChannel = None
):
    await interaction.response.defer(ephemeral=True)
    target_channel = salon or interaction.channel

    if not isinstance(target_channel, discord.TextChannel):
        await interaction.followup.send("❌ Seuls les salons textuels peuvent être analysés.", ephemeral=True)
        return

    if nombre_vocaux <= 0:
        await interaction.followup.send("❌ Le nombre de vocaux doit être supérieur à 0.", ephemeral=True)
        return

    limite_vocaux = min(nombre_vocaux, 15)  # Sécurité pour éviter de saturer la payload
    extensions_valides = [".ogg", ".mp3", ".wav", ".m4a"]
    paris_tz = ZoneInfo("Europe/Paris")

    # 1. Scan des messages pour trouver les pièces jointes audio
    vocaux_trouves = []
    async for msg in target_channel.history(limit=250, oldest_first=False):
        if msg.attachments:
            for att in msg.attachments:
                if any(att.filename.lower().endswith(ext) for ext in extensions_valides):
                    vocaux_trouves.append((msg, att))
                    if len(vocaux_trouves) >= limite_vocaux:
                        break
        if len(vocaux_trouves) >= limite_vocaux:
            break

    if not vocaux_trouves:
        await interaction.followup.send(
            f"❌ Aucune note vocale trouvée dans les derniers messages de {target_channel.mention}.",
            ephemeral=True
        )
        return

    await interaction.followup.send(
        f"⏳ **Téléchargement et analyse de {len(vocaux_trouves)} note(s) vocale(s) de {target_channel.mention} en cours...**",
        ephemeral=True
    )

    # 2. Téléchargement des audios en mémoire dans l'ordre chronologique
    vocaux_trouves.reverse()
    pieces_audio = []

    for idx, (msg, att) in enumerate(vocaux_trouves, 1):
        try:
            audio_bytes = await att.read()
            date_paris = msg.created_at.astimezone(paris_tz).strftime("%H:%M")
            mime = att.content_type or "audio/ogg"
            
            pieces_audio.append({
                "index": idx,
                "auteur": msg.author.display_name,
                "heure": date_paris,
                "nom_fichier": att.filename,
                "mime": mime,
                "bytes": audio_bytes
            })
        except Exception as e:
            print(f"Erreur téléchargement vocal {att.filename}: {e}")

    if not pieces_audio:
        await interaction.followup.send("❌ Impossible de lire les fichiers audio récupérés.", ephemeral=True)
        return

    # 3. Traitement global par Gemini
    rapport = await synthetiser_multiples_vocaux_ia(pieces_audio, target_channel.name)

    # 4. Envoi de l'embed éphémère (découpé si très long)
    if len(rapport) <= 3900:
        embed = discord.Embed(
            title=f"🎙️ SYNTHÈSE DE {len(pieces_audio)} VOCAUX — #{target_channel.name}",
            description=rapport,
            color=discord.Color.teal()
        )
        embed.set_footer(text=f"Demandé par {interaction.user.display_name} • Visible uniquement par toi")
        await interaction.followup.send(embed=embed, ephemeral=True)
    else:
        morceaux = decouper_texte_intelligent(rapport, limite=1900)
        await interaction.followup.send(
            content=f"🎙️ **SYNTHÈSE DE {len(pieces_audio)} VOCAUX — #{target_channel.name}**\n*(Visible uniquement par toi)*\n\n" + morceaux[0],
            ephemeral=True
        )
        for chunk in morceaux[1:]:
            await interaction.followup.send(content=chunk, ephemeral=True)

# Suivi des salons où le brouilleur est actif : ensemble d'IDs de salons
SALONS_BROUILLEUR_ACTIFS = set()

async def transformer_en_charabia_ia(texte_original: str) -> str:
    """Transforme un message en une version à peine compréhensible / déformée."""
    prompt = (
        "Tu es un déformateur de phrases comique.\n"
        f"Voici un message : \"{texte_original}\"\n\n"
        "Consigne :\n"
        "Réécris ce message pour qu'il soit À PEINE compréhensible : utilise des synonymes bizarres, "
        "une syntaxe bancale, un argot étrange ou des tournures alambiquées, tout en gardant l'idée de base.\n"
        "Renvoie UNIQUEMENT la phrase transformée, sans guillemets ni introduction."
    )
    try:
        response = await asyncio.to_thread(
            gemini_client.models.generate_content,
            model=MODEL_NAME,
            contents=prompt
        )
        return response.text.strip()
    except Exception:
        # Fallback si l'IA ne répond pas
        return "".join(c if random.random() > 0.15 else "..." for c in texte_original)

@bot.tree.command(
    name="activer_brouilleur",
    description="Remplace tous les messages envoyés dans ce salon par une version à peine compréhensible."
)
@app_commands.describe(salon="Optionnel : salon à cibler (par défaut : salon actuel)")
@app_commands.check(est_orga_ou_admin)
async def activer_brouilleur(interaction: discord.Interaction, salon: discord.TextChannel = None):
    ch = salon or interaction.channel
    if not isinstance(ch, discord.TextChannel):
        await interaction.response.send_message("❌ Cette commande ne fonctionne que dans un salon textuel.", ephemeral=True)
        return

    SALONS_BROUILLEUR_ACTIFS.add(ch.id)
    await interaction.response.send_message(
        f"🌀 **Brouilleur activé dans {ch.mention} !** Tous les messages envoyés seront remplacés.",
        ephemeral=True
    )


@bot.tree.command(
    name="desactiver_brouilleur",
    description="Désactive le brouillage des messages pour ce salon."
)
@app_commands.describe(salon="Optionnel : salon à cibler (par défaut : salon actuel)")
@app_commands.check(est_orga_ou_admin)
async def desactiver_brouilleur(interaction: discord.Interaction, salon: discord.TextChannel = None):
    ch = salon or interaction.channel
    if ch.id in SALONS_BROUILLEUR_ACTIFS:
        SALONS_BROUILLEUR_ACTIFS.remove(ch.id)
        await interaction.response.send_message(f"✅ **Brouilleur désactivé** dans {ch.mention}.", ephemeral=True)
    else:
        await interaction.response.send_message(f"ℹ️ Le brouilleur n'était pas actif dans {ch.mention}.", ephemeral=True)

async def generer_fun_facts_candidat_ia(candidat_nom: str, messages_candidat: list[str], messages_tiers: list[str]) -> str:
    """Génère 3 fun facts satiriques et drôles basés sur les interactions récentes."""
    texte_perso = "\n".join(messages_candidat) if messages_candidat else "Peu de messages directs."
    texte_autres = "\n".join(messages_tiers) if messages_tiers else "Peu de mentions externes."

    prompt = (
        "Tu es le commentateur officiel et biographe satirique d'un jeu de stratégie sur Discord (type Koh-Lanta / Survivor).\n"
        f"CANDIDAT CIBLÉ : **{candidat_nom}**\n\n"
        f"CE QU'IL DIT SUR LE SERVEUR :\n{texte_perso[:8000]}\n\n"
        f"CE QUE LES AUTRES DISENT DE LUI :\n{texte_autres[:6000]}\n\n"
        "MISSION :\n"
        "Rédige exactement 3 « FUN FACTS » (anecdotes comiques, statistiques absurdes ou secrets de polichinelle) "
        "sur ce candidat en te basant sur ses VRAIES interactions récentes.\n\n"
        "RÈGLES DU JEU :\n"
        "1. 100% DISCORD & STRATÉGIE : Appuie-toi sur ses hésitations, ses promesses en l'air, ses tics de langage, "
        "ses temps de réaction, son obsession pour un joueur ou ses théories bancales.\n"
        "2. HUMOUR & SECOND DEGRÉ : C'est du chambrage amical et bienveillant, pas de méchanceté gratuite.\n"
        "3. FORMAT D'AFFICHAGE (STRICT) :\n"
        "- 💡 **[Titre percutant] :** [Explication drôle en 1 ou 2 phrases]\n"
        "- 📊 **[Titre percutant] :** [Statistique inventée ou habitude comique]\n"
        "- 🕵️ **[Titre percutant] :** [Contradiction flagrante ou secret bancal]\n\n"
        "Renvoie UNIQUEMENT les 3 bullet points sans texte introductif."
    )

    try:
        response = await asyncio.to_thread(
            gemini_client.models.generate_content,
            model=MODEL_NAME,
            contents=prompt
        )
        return response.text.strip()
    except Exception as e:
        return f"💡 **Le mystère reste entier :** Les serveurs ont surchauffé en tentant d'analyser son jeu ({e})."

@bot.tree.command(
    name="fun_fact",
    description="Génère 3 anecdotes absurdes et drôles sur un candidat d'après ses récents messages."
)
@app_commands.describe(
    candidat="Le candidat à passer au crible",
    public="Afficher publiquement dans le salon ? (Défaut : Vrai)"
)
@app_commands.check(est_orga_ou_admin)
async def fun_fact(
    interaction: discord.Interaction,
    candidat: discord.Member,
    public: bool = True
):
    await interaction.response.defer(ephemeral=not public)
    guild = interaction.guild

    nom_candidat_clean = nettoyer_texte(candidat.display_name)
    pseudo_global_clean = nettoyer_texte(candidat.name)
    mention_id = str(candidat.id)

    messages_candidat = []
    messages_tiers = []

    salons_cibles = [
        ch for ch in guild.text_channels
        if (est_categorie_candidate(ch.category) or ch.name.lower() == "log-deplacements")
        and not ch.name.startswith("🔒arch-")
    ]

    for channel in salons_cibles:
        est_salon_log = (channel.name.lower() == "log-deplacements")
        try:
            async for msg in channel.history(limit=30, oldest_first=False):
                if msg.author.bot and not est_salon_log:
                    continue
                contenu = msg.content.strip()
                if not contenu or contenu.startswith(("/", "!")):
                    continue

                if msg.author.id == candidat.id:
                    messages_candidat.append(f"[#{channel.name}] {contenu}")
                else:
                    contenu_clean = nettoyer_texte(contenu)
                    if (nom_candidat_clean in contenu_clean 
                        or pseudo_global_clean in contenu_clean 
                        or mention_id in msg.content):
                        messages_tiers.append(f"[#{channel.name}] {msg.author.display_name}: {contenu}")

                if len(messages_candidat) >= 15 and len(messages_tiers) >= 10:
                    break
        except Exception:
            continue

        if len(messages_candidat) >= 15 and len(messages_tiers) >= 10:
            break

    if not messages_candidat and not messages_tiers:
        await interaction.followup.send(
            f"👻 **Fun Fact sur {candidat.mention} :** Il est tellement discret sur le serveur qu'aucun message récent n'a pu être intercepté. Un vrai fantôme !",
            ephemeral=not public
        )
        return

    messages_candidat.reverse()
    messages_tiers.reverse()

    faits_texte = await generer_fun_facts_candidat_ia(
        candidat_nom=candidat.display_name,
        messages_candidat=messages_candidat,
        messages_tiers=messages_tiers
    )

    embed = discord.Embed(
        title=f"🎲 LE SAVIEZ-VOUS ? — {candidat.display_name.upper()}",
        description=f"Voici les dossiers confidentiels interceptés sur {candidat.mention} :\n\n{faits_texte}",
        color=discord.Color.from_rgb(244, 127, 255)
    )
    embed.set_thumbnail(url=candidat.display_avatar.url)
    embed.set_footer(text=f"Basé sur l'activité récente • Observatoire du Serveur")

    await interaction.followup.send(embed=embed, ephemeral=not public)

# ========================================================
# SYSTÈME DE BUZZER VOCAL AVEC ARRÊT / CLÔTURE
# ========================================================

SESSION_BUZZER_ACTIVE = {}  # {channel_id: BuzzerMultiView}

class BuzzerMultiView(discord.ui.View):
    def __init__(self, channel_id: int, numero_question: int = 1):
        super().__init__(timeout=None)
        self.channel_id = channel_id
        self.numero_question = numero_question
        self.actif = True
        self.gagnant = None

    @discord.ui.button(label="🚨 BUZZER !", style=discord.ButtonStyle.danger, custom_id="btn_buzz_action")
    async def buzzer_action(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not self.actif:
            await interaction.response.send_message("⛔ Trop tard, quelqu'un a déjà buzzé !", ephemeral=True)
            return

        self.actif = False
        self.gagnant = interaction.user

        button.disabled = True
        button.label = f"🔒 BUZZÉ PAR {interaction.user.display_name.upper()}"
        button.style = discord.ButtonStyle.secondary

        # 1. Bouton Question Suivante (Orgas)
        bouton_next = discord.ui.Button(
            label="🔄 Question suivante", 
            style=discord.ButtonStyle.primary, 
            custom_id="btn_buzz_next"
        )

        # 2. Bouton Clôturer l'épreuve (Orgas)
        bouton_stop = discord.ui.Button(
            label="🛑 Clôturer l'épreuve", 
            style=discord.ButtonStyle.danger, 
            custom_id="btn_buzz_stop"
        )

        async def next_callback(next_inter: discord.Interaction):
            if not est_orga_ou_admin(next_inter):
                await next_inter.response.send_message("⛔ Réservé aux Orgas.", ephemeral=True)
                return

            bouton_next.disabled = True
            bouton_stop.disabled = True
            await next_inter.response.edit_message(view=self)

            nouvelle_vue = BuzzerMultiView(channel_id=self.channel_id, numero_question=self.numero_question + 1)
            SESSION_BUZZER_ACTIVE[self.channel_id] = nouvelle_vue

            embed_relance = discord.Embed(
                title=f"⚡ BUZZER — QUESTION #{nouvelle_vue.numero_question}",
                description="👉 *Micro ouvert ! Cliquez dès que vous avez la réponse.*",
                color=discord.Color.gold()
            )
            embed_relance.set_footer(text="Buzzer réarmé")
            await next_inter.channel.send(embed=embed_relance, view=nouvelle_vue)

        async def stop_callback(stop_inter: discord.Interaction):
            if not est_orga_ou_admin(stop_inter):
                await stop_inter.response.send_message("⛔ Réservé aux Orgas.", ephemeral=True)
                return

            self.clear_items()
            await stop_inter.response.edit_message(view=self)

            SESSION_BUZZER_ACTIVE.pop(self.channel_id, None)

            embed_fin = discord.Embed(
                title="🛑 ÉPREUVE BUZZER TERMINÉE",
                description=f"La session de buzzer s'arrête ici après **{self.numero_question} question(s)**.",
                color=discord.Color.dark_grey()
            )
            await stop_inter.channel.send(embed=embed_fin)

        bouton_next.callback = next_callback
        bouton_stop.callback = stop_callback

        self.add_item(bouton_next)
        self.add_item(bouton_stop)

        await interaction.response.edit_message(view=self)

        embed_win = discord.Embed(
            title=f"🔔 BUZZ VALIDÉ — QUESTION #{self.numero_question}",
            description=(
                f"🥇 **{interaction.user.mention}** a buzzé en premier !\n\n"
                f"🎙️ À toi de répondre dans le vocal."
            ),
            color=discord.Color.green()
        )
        embed_win.set_thumbnail(url=interaction.user.display_avatar.url)
        await interaction.channel.send(embed=embed_win)


@bot.tree.command(
    name="buzzer",
    description="Lance la session de buzzer vocal."
)
@app_commands.describe(question="Optionnel : texte de la question")
@app_commands.check(est_orga_ou_admin)
async def buzzer(interaction: discord.Interaction, question: str = "Question en cours..."):
    vue = BuzzerMultiView(channel_id=interaction.channel_id, numero_question=1)
    SESSION_BUZZER_ACTIVE[interaction.channel_id] = vue

    embed = discord.Embed(
        title="⚡ BUZZER — QUESTION #1",
        description=f"**{question}**\n\n👉 *Le premier qui clique ci-dessous prend la parole en vocal !*",
        color=discord.Color.gold()
    )
    embed.set_footer(text="Système de rapidité vocal")

    await interaction.response.send_message(embed=embed, view=vue)


@bot.tree.command(
    name="arreter_buzzer",
    description="Force l'arrêt du buzzer en cours dans le salon."
)
@app_commands.check(est_orga_ou_admin)
async def arreter_buzzer(interaction: discord.Interaction):
    ch_id = interaction.channel_id

    if ch_id in SESSION_BUZZER_ACTIVE:
        vue = SESSION_BUZZER_ACTIVE.pop(ch_id)
        vue.actif = False
        vue.stop()

        embed_fin = discord.Embed(
            title="🛑 BUZZER CLÔTURÉ",
            description="L'épreuve est terminée, tous les buzzers de ce salon sont désactivés.",
            color=discord.Color.dark_grey()
        )
        await interaction.response.send_message(embed=embed_fin)
    else:
        await interaction.response.send_message("ℹ️ Aucun buzzer n'est actif dans ce salon.", ephemeral=True)

# ========================================================
# CONFRONTATIONS 1v1 (ACCEPTE RÔLE OU MEMBRE DIRECTEMENT)
# ========================================================

def extraire_duels_depuis_texte(texte: str) -> tuple[dict[int, int], dict[int, int]]:
    """Extrait les IDs des rouges et des jaunes ordonnés de 1 à N (rôles ou membres)."""
    lignes = texte.split("\n")
    rouges = {}
    jaunes = {}
    equipe_actuelle = None

    for ligne in lignes:
        ligne_clean = nettoyer_texte(ligne)
        if "rouge" in ligne_clean:
            equipe_actuelle = "rouge"
            continue
        elif "jaune" in ligne_clean:
            equipe_actuelle = "jaune"
            continue

        if not equipe_actuelle:
            continue

        # Détecte le numéro du duel (1 à 10...)
        match_num = re.search(r"^[^\d]*(\d+)", ligne.strip())
        # Détecte n'importe quelle mention Discord : membre (<@123>, <@!123>) ou rôle (<@&123>)
        match_target = re.search(r"<@&?!?(\d+)>", ligne)

        if match_num and match_target:
            numero = int(match_num.group(1))
            cible_id = int(match_target.group(1))
            if equipe_actuelle == "rouge":
                rouges[numero] = cible_id
            else:
                jaunes[numero] = cible_id

    return rouges, jaunes


def resoudre_cible_discord(guild: discord.Guild, cible_id: int):
    """Résout l'ID en Rôle ou Membre (et privilégie le rôle perso si c'est un membre)."""
    # 1. Si c'est directement un rôle mentionné
    role = guild.get_role(cible_id)
    if role:
        return role, formater_nom_salon(role.name), role.mention

    # 2. Si c'est un membre mentionné
    membre = guild.get_member(cible_id)
    if membre:
        # On cherche son rôle personnel s'il existe
        r_perso = trouver_role_personnel(membre)
        cible_perm = r_perso if r_perso else membre
        nom_salon = formater_nom_salon(membre.display_name)
        return cible_perm, nom_salon, membre.mention

    return None, None, None


@bot.tree.command(
    name="creer_duels_message",
    description="Crée les salons 1v1 (écrit + vocal) depuis un message (gère rôles ou candidats)."
)
@app_commands.describe(message_id_ou_lien="L'ID ou le lien du message listant les duels de 1 à 10")
@app_commands.check(est_orga_ou_admin)
async def creer_duels_message(interaction: discord.Interaction, message_id_ou_lien: str):
    # Accusé de réception immédiat dès la première ligne
    await interaction.response.defer(ephemeral=True)
    guild = interaction.guild

    categorie = guild.get_channel(CATEGORY_EPREUVE_ID)
    if not categorie or not isinstance(categorie, discord.CategoryChannel):
        await interaction.followup.send(f"❌ Catégorie Épreuves introuvable (ID: `{CATEGORY_EPREUVE_ID}`).", ephemeral=True)
        return

    # 1. Extraction ciblée du salon et de l'ID sans balayer tout le serveur
    source_msg = None
    lien_propre = message_id_ou_lien.strip()

    if "discord.com/channels/" in lien_propre:
        parties = lien_propre.split("/")
        try:
            channel_id = int(parties[-2])
            msg_id = int(parties[-1])
            ch = guild.get_channel(channel_id)
            if ch:
                source_msg = await ch.fetch_message(msg_id)
        except Exception:
            pass
    else:
        try:
            msg_id = int(lien_propre)
            source_msg = await interaction.channel.fetch_message(msg_id)
        except Exception:
            pass

    if not source_msg:
        await interaction.followup.send(
            "❌ Message introuvable. Si le message est dans un autre salon, colle son **lien direct** (Clic droit > Copier le lien du message).",
            ephemeral=True
        )
        return

    texte_brut = source_msg.content
    if source_msg.embeds and source_msg.embeds[0].description:
        texte_brut += "\n" + source_msg.embeds[0].description

    rouges_dict, jaunes_dict = extraire_duels_depuis_texte(texte_brut)
    numeros_communs = sorted(list(set(rouges_dict.keys()) & set(jaunes_dict.keys())))

    if not numeros_communs:
        await interaction.followup.send(
            "❌ Aucun duel apparié trouvé. Vérifie la présence des numéros et des mentions (ex: `1. @Lucas`).",
            ephemeral=True
        )
        return

    role_spectateurs = discord.utils.get(guild.roles, name=ROLE_SPECTATEURS_NAME)
    role_orgas = discord.utils.get(guild.roles, name=ROLE_ORGAS_NAME)

    duels_crees = []

    for num in numeros_communs:
        cible_r, nom_r, mention_r = resoudre_cible_discord(guild, rouges_dict[num])
        cible_j, nom_j, mention_j = resoudre_cible_discord(guild, jaunes_dict[num])

        if not cible_r or not cible_j:
            continue

        overwrites_text = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False, read_messages=False),
            guild.me: discord.PermissionOverwrite(view_channel=True, read_messages=True, send_messages=True),
            cible_r: discord.PermissionOverwrite(view_channel=True, read_messages=True, read_message_history=True, send_messages=True),
            cible_j: discord.PermissionOverwrite(view_channel=True, read_messages=True, read_message_history=True, send_messages=True)
        }

        overwrites_voice = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False, connect=False),
            guild.me: discord.PermissionOverwrite(view_channel=True, connect=True, speak=True, mute_members=True),
            cible_r: discord.PermissionOverwrite(view_channel=True, connect=True, speak=True, stream=True, use_voice_activation=True),
            cible_j: discord.PermissionOverwrite(view_channel=True, connect=True, speak=True, stream=True, use_voice_activation=True)
        }

        if role_spectateurs:
            overwrites_text[role_spectateurs] = get_spectateur_overwrites()
            overwrites_voice[role_spectateurs] = get_spectateur_voice_overwrites()

        if role_orgas:
            overwrites_text[role_orgas] = discord.PermissionOverwrite(view_channel=True, read_messages=True, read_message_history=True, send_messages=True)
            overwrites_voice[role_orgas] = discord.PermissionOverwrite(view_channel=True, connect=True, speak=True, mute_members=True, deafen_members=True, move_members=True)

        nom_base = f"duel-{num}-{nom_r}-vs-{nom_j}"

        # 1. Salon Textuel
        salon_txt = await guild.create_text_channel(
            name=f"⚔️・{nom_base}",
            category=categorie,
            overwrites=overwrites_text
        )

        # 2. Salon Vocal
        salon_voc = await guild.create_voice_channel(
            name=f"🔊・{nom_base}",
            category=categorie,
            overwrites=overwrites_voice
        )

        await salon_txt.send(
            f"⚔️ **DUEL #{num} : {mention_r} (Rouge) 🆚 {mention_j} (Jaune)**\n\n"
            f"🔊 Salon vocal : {salon_voc.mention}\n"
            f"*(Seuls les deux duellistes, le staff et les spectateurs ont accès)*"
        )

        duels_crees.append(f"**Duel #{num} :** {salon_txt.mention} & {salon_voc.mention}")
        await asyncio.sleep(0.4)

    # Réponse finale
    await interaction.followup.send(
        f"✅ **{len(duels_crees)} duels (Écrit + Vocal) créés dans {categorie.name} !**\n\n" + "\n".join(duels_crees),
        ephemeral=True
    )

# ========================================================
# ROULETTE INTERACTIVE & REJOUABLE
# ========================================================

NUMEROS_ROUGES = {1, 3, 5, 7, 9, 12, 14, 16, 18, 19, 21, 23, 25, 27, 30, 32, 34, 36}
NUMEROS_NOIRS = {2, 4, 6, 8, 10, 11, 13, 15, 17, 20, 22, 24, 26, 28, 29, 31, 33, 35}

class MiseRouletteModal(discord.ui.Modal):
    def __init__(self, vue_roulette, type_pari: str):
        super().__init__(title=f"Miser sur : {type_pari.upper()}")
        self.vue_roulette = vue_roulette
        self.type_pari = type_pari

        self.mise_input = discord.ui.TextInput(
            label="Montant de votre mise (jetons)",
            placeholder="Ex: 50, 100, 250...",
            min_length=1,
            max_length=6,
            required=True
        )
        self.add_item(self.mise_input)

    async def on_submit(self, interaction: discord.Interaction):
        try:
            valeur = int(self.mise_input.value.strip())
            if valeur <= 0:
                raise ValueError
        except ValueError:
            await interaction.response.send_message("❌ Saisis un nombre entier positif valide.", ephemeral=True)
            return

        self.vue_roulette.enregistrer_pari(interaction.user, self.type_pari, valeur)
        await interaction.response.send_message(
            f"✅ Pari validé : **{valeur} jetons** sur **{self.type_pari.upper()}** !", 
            ephemeral=True
        )
        await self.vue_roulette.actualiser_panneau()


class RouletteInteractiveView(discord.ui.View):
    def __init__(self, message_origine=None):
        super().__init__(timeout=40)
        self.message = message_origine
        self.paris = {}  # {user_id: {"membre": Member, "mises": {type_pari: montant}}}
        self.phase_terminee = False

    def enregistrer_pari(self, membre: discord.Member, type_pari: str, montant: int):
        if membre.id not in self.paris:
            self.paris[membre.id] = {"membre": membre, "mises": {}}
        self.paris[membre.id]["mises"][type_pari] = self.paris[membre.id]["mises"].get(type_pari, 0) + montant

    def generer_embed_attente(self, temps_restant: int) -> discord.Embed:
        embed = discord.Embed(
            title="🎰 CASINO — TABLE DE LA ROULETTE",
            description=(
                "👉 **Cliquez sur une option pour choisir votre mise sur-mesure !**\n\n"
                f"⏳ **Tirage de la bille dans :** `{temps_restant}s`\n"
                "━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
            ),
            color=discord.Color.gold()
        )
        
        if not self.paris:
            embed.add_field(name="👥 Joueurs en lice", value="*Aucune mise pour l'instant...*", inline=False)
        else:
            recap_joueurs = []
            for data in self.paris.values():
                details = ", ".join([f"{k.upper()}: {v}j" for k, v in data["mises"].items()])
                recap_joueurs.append(f"▫️ **{data['membre'].display_name}** ➔ `{details}`")
            embed.add_field(name=f"👥 Paris actifs ({len(self.paris)})", value="\n".join(recap_joueurs), inline=False)

        embed.set_footer(text="Gains : Vert x36 • Rouge/Noir/Pair/Impair x2")
        return embed

    async def actualiser_panneau(self):
        if self.message and not self.phase_terminee:
            try:
                await self.message.edit(embed=self.generer_embed_attente(temps_restant=20), view=self)
            except Exception:
                pass

    @discord.ui.button(label="🔴 Rouge (x2)", style=discord.ButtonStyle.danger, row=0)
    async def btn_rouge(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(MiseRouletteModal(self, "rouge"))

    @discord.ui.button(label="⚫ Noir (x2)", style=discord.ButtonStyle.secondary, row=0)
    async def btn_noir(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(MiseRouletteModal(self, "noir"))

    @discord.ui.button(label="🟢 Zéro (x36)", style=discord.ButtonStyle.success, row=0)
    async def btn_vert(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(MiseRouletteModal(self, "vert"))

    @discord.ui.button(label="Pair (x2)", style=discord.ButtonStyle.primary, row=1)
    async def btn_pair(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(MiseRouletteModal(self, "pair"))

    @discord.ui.button(label="Impair (x2)", style=discord.ButtonStyle.primary, row=1)
    async def btn_impair(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(MiseRouletteModal(self, "impair"))


class RejouerRouletteView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=60)

    @discord.ui.button(label="🔄 Relancer la Roulette", style=discord.ButtonStyle.green)
    async def rejouer(self, interaction: discord.Interaction, button: discord.ui.Button):
        for item in self.children:
            item.disabled = True
        await interaction.response.edit_message(view=self)
        
        nouvelle_vue = RouletteInteractiveView()
        msg = await interaction.channel.send(embed=nouvelle_vue.generer_embed_attente(30), view=nouvelle_vue)
        nouvelle_vue.message = msg
        asyncio.create_task(lancer_cycle_roulette(msg, nouvelle_vue))

    @discord.ui.button(label="🚪 Quitter le Casino", style=discord.ButtonStyle.grey)
    async def quitter(self, interaction: discord.Interaction, button: discord.ui.Button):
        for item in self.children:
            item.disabled = True
        await interaction.response.edit_message(view=self)
        await interaction.channel.send("🚪 **La table de roulette est désormais fermée.** Merci pour vos jeux !")


async def lancer_cycle_roulette(message: discord.Message, vue: RouletteInteractiveView):
    # Compte à rebours avant tirage
    for t in range(25, 0, -5):
        await asyncio.sleep(5)
        if vue.phase_terminee:
            return
        try:
            await message.edit(embed=vue.generer_embed_attente(temps_restant=t), view=vue)
        except Exception:
            pass

    vue.phase_terminee = True
    for child in vue.children:
        child.disabled = True
    try:
        await message.edit(view=vue)
    except Exception:
        pass

    # Tirage
    numero = random.randint(0, 36)
    if numero == 0:
        couleur = "vert"
        emoji = "🟢"
    elif numero in NUMEROS_ROUGES:
        couleur = "rouge"
        emoji = "🔴"
    else:
        couleur = "noir"
        emoji = "⚫"

    est_pair = (numero % 2 == 0) and (numero != 0)
    est_impair = (numero % 2 != 0)

    # Bilan
    gains_total = []
    pertes_total = []

    for user_id, data in vue.paris.items():
        joueur = data["membre"]
        profit = 0
        total_mise = sum(data["mises"].values())

        for choix, mise in data["mises"].items():
            if choix == "rouge" and couleur == "rouge":
                profit += mise * 2
            elif choix == "noir" and couleur == "noir":
                profit += mise * 2
            elif choix == "vert" and couleur == "vert":
                profit += mise * 36
            elif choix == "pair" and est_pair:
                profit += mise * 2
            elif choix == "impair" and est_impair:
                profit += mise * 2

        if profit > 0:
            net = profit - total_mise
            signe = f"+{net}" if net > 0 else str(net)
            gains_total.append(f"🏆 {joueur.mention} : **{profit} jetons** remportés *(Bilan: `{signe}j`)*")
        else:
            pertes_total.append(f"💀 {joueur.display_name} : -{total_mise} jetons")

    desc_res = (
        f"🎡 La bille s'est arrêtée sur :\n\n"
        f"# {emoji} {numero} ({couleur.upper()})\n"
        f"Propriétés : `{'PAIR' if est_pair else ('IMPAIR' if est_impair else 'ZÉRO')}`\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
    )

    if gains_total:
        desc_res += "**🎉 JOUEURS GAGNANTS :**\n" + "\n".join(gains_total) + "\n\n"
    else:
        desc_res += "💀 **Aucun joueur gagnant sur ce tour ! La banque ramasse tout.**\n\n"

    if pertes_total:
        desc_res += f"*(Mises perdues : {', '.join(pertes_total)})*"

    embed_fin = discord.Embed(
        title="🎰 RÉSULTAT OFFICIEL DE LA ROULETTE",
        description=desc_res,
        color=discord.Color.green() if gains_total else discord.Color.red()
    )

    vue_rejouer = RejouerRouletteView()
    await message.channel.send(embed=embed_fin, view=vue_rejouer)


@bot.tree.command(name="roulette", description="Lance la table de Roulette interactive avec mises personnalisées.")
@app_commands.check(est_orga_ou_admin)
async def roulette(interaction: discord.Interaction):
    vue = RouletteInteractiveView()
    embed = vue.generer_embed_attente(temps_restant=30)
    await interaction.response.send_message(embed=embed, view=vue)
    msg = await interaction.original_response()
    vue.message = msg
    asyncio.create_task(lancer_cycle_roulette(msg, vue))

# ========================================================
# UTILITAIRES DE CARTES POUR LE BLACKJACK
# ========================================================

SYMBOLES_CARTES = ["♠️", "♥️", "♦️", "♣️"]
VALEURS_CARTES = {
    "2": 2, "3": 3, "4": 4, "5": 5, "6": 6, "7": 7, "8": 8, "9": 9, "10": 10,
    "J": 10, "Q": 10, "K": 10, "A": 11
}

def creer_paquet() -> list[str]:
    """Génère un paquet de 52 cartes mélangées."""
    paquet = []
    for sym in SYMBOLES_CARTES:
        for val in VALEURS_CARTES.keys():
            paquet.append(f"{val}{sym}")
    random.shuffle(paquet)
    return paquet

def calculer_score(main: list[str]) -> int:
    """Calcule le score d'une main en gérant les As (1 ou 11)."""
    score = 0
    as_count = 0
    for carte in main:
        # Extrait la valeur de la carte en retirant le symbole emoji
        val = carte[:-2] if carte.endswith(("♠️", "♥️", "♦️", "♣️")) else carte[:-1]
        score += VALEURS_CARTES.get(val, 0)
        if val == "A":
            as_count += 1

    # Ajustement des As de 11 à 1 si le joueur dépasse 21
    while score > 21 and as_count > 0:
        score -= 10
        as_count -= 1
    return score

# ========================================================
# BLACKJACK MULTIJOUEUR AVEC MISES & REJOUABILITÉ
# ========================================================

class MiseBlackjackModal(discord.ui.Modal):
    def __init__(self, vue_table):
        super().__init__(title="Rejoindre la table de Blackjack")
        self.vue_table = vue_table

        self.mise_input = discord.ui.TextInput(
            label="Votre mise pour cette main",
            placeholder="Ex: 50, 100, 500...",
            min_length=1,
            max_length=6,
            required=True
        )
        self.add_item(self.mise_input)

    async def on_submit(self, interaction: discord.Interaction):
        try:
            valeur = int(self.mise_input.value.strip())
            if valeur <= 0:
                raise ValueError
        except ValueError:
            await interaction.response.send_message("❌ Saisis un nombre positif valide.", ephemeral=True)
            return

        if any(j["membre"].id == interaction.user.id for j in self.vue_table.joueurs):
            await interaction.response.send_message("⚠️ Tu es déjà assis à la table !", ephemeral=True)
            return

        if len(self.vue_table.joueurs) >= 6:
            await interaction.response.send_message("⛔ Table pleine (6 joueurs maximum).", ephemeral=True)
            return

        self.vue_table.joueurs.append({
            "membre": interaction.user,
            "mise": valeur,
            "cartes": [],
            "statut": "en_jeu"
        })

        await interaction.response.send_message(f"✅ Installé à la table avec une mise de **{valeur} jetons** !", ephemeral=True)
        await self.vue_table.actualiser_panneau()


class InscriptionBlackjackView(discord.ui.View):
    def __init__(self, message=None):
        super().__init__(timeout=30)
        self.message = message
        self.joueurs = []  # [{"membre": m, "mise": int, "cartes": [], "statut": str}]

    def generer_embed(self, temps: int) -> discord.Embed:
        embed = discord.Embed(
            title="♠️ TABLE DE BLACKJACK — OUVERTURE DES MISES",
            description=(
                "👉 Cliquez sur **« 🪑 Rejoindre & Miser »** pour poser vos jetons !\n\n"
                f"⏳ **Distribution dans :** `{temps}s`\n"
                "━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
            ),
            color=discord.Color.dark_blue()
        )
        if not self.joueurs:
            embed.add_field(name="🪑 Sièges occupés (0/6)", value="*La table est vide...*", inline=False)
        else:
            lignes = [f"▫️ **{j['membre'].display_name}** : mise `{j['mise']} jetons`" for j in self.joueurs]
            embed.add_field(name=f"🪑 Sièges occupés ({len(self.joueurs)}/6)", value="\n".join(lignes), inline=False)
        return embed

    async def actualiser_panneau(self):
        if self.message:
            try:
                await self.message.edit(embed=self.generer_embed(temps=15), view=self)
            except Exception:
                pass

    @discord.ui.button(label="🪑 Rejoindre & Miser", style=discord.ButtonStyle.green)
    async def btn_rejoindre(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(MiseBlackjackModal(self))


class TourBlackjackView(discord.ui.View):
    def __init__(self, joueur_actuel: discord.Member):
        super().__init__(timeout=25)
        self.joueur_actuel = joueur_actuel
        self.decision = None

    @discord.ui.button(label="🃏 Tirer (Hit)", style=discord.ButtonStyle.primary)
    async def tirer(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.joueur_actuel.id:
            await interaction.response.send_message("⛔ Ce n'est pas votre tour !", ephemeral=True)
            return
        self.decision = "hit"
        self.stop()
        await interaction.response.defer()

    @discord.ui.button(label="🛑 Rester (Stand)", style=discord.ButtonStyle.secondary)
    async def rester(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.joueur_actuel.id:
            await interaction.response.send_message("⛔ Ce n'est pas votre tour !", ephemeral=True)
            return
        self.decision = "stand"
        self.stop()
        await interaction.response.defer()


class RejouerBlackjackView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=60)

    @discord.ui.button(label="🔄 Relancer une donne", style=discord.ButtonStyle.green)
    async def rejouer(self, interaction: discord.Interaction, button: discord.ui.Button):
        for item in self.children:
            item.disabled = True
        await interaction.response.edit_message(view=self)

        nouvelle_vue = InscriptionBlackjackView()
        msg = await interaction.channel.send(embed=nouvelle_vue.generer_embed(20), view=nouvelle_vue)
        nouvelle_vue.message = msg
        asyncio.create_task(lancer_partie_blackjack(msg, nouvelle_vue))

    @discord.ui.button(label="🚪 Quitter la table", style=discord.ButtonStyle.grey)
    async def quitter(self, interaction: discord.Interaction, button: discord.ui.Button):
        for item in self.children:
            item.disabled = True
        await interaction.response.edit_message(view=self)
        await interaction.channel.send("🚪 **La table de Blackjack est fermée.** Merci aux joueurs !")


async def lancer_partie_blackjack(message: discord.Message, vue_inscr: InscriptionBlackjackView):
    # Compte à rebours
    for s in range(20, 0, -5):
        await asyncio.sleep(5)
        try:
            await message.edit(embed=vue_inscr.generer_embed(s), view=vue_inscr)
        except Exception:
            pass

    for item in vue_inscr.children:
        item.disabled = True
    try:
        await message.edit(view=vue_inscr)
    except Exception:
        pass

    joueurs = vue_inscr.joueurs
    if not joueurs:
        await message.channel.send("❌ Aucun joueur n'a rejoint la table. Partie annulée.")
        return

    paquet = creer_paquet()
    for j in joueurs:
        j["cartes"] = [paquet.pop(), paquet.pop()]
    carte_visible_banque = paquet.pop()
    cartes_banque = [carte_visible_banque, paquet.pop()]

    channel = message.channel

    # Tours des joueurs
    for j in joueurs:
        while True:
            score = calculer_score(j["cartes"])
            if score >= 21:
                break

            cartes_texte = " ".join(j["cartes"])
            embed_tour = discord.Embed(
                title=f"🎲 TOUR DE : {j['membre'].display_name.upper()} (Mise: {j['mise']}j)",
                description=(
                    f"🏦 **Carte visible Banque :** `{carte_visible_banque}`\n"
                    f"👤 **Vos cartes :** {cartes_texte} *(Score : **{score}**)*\n\n"
                    f"👉 {j['membre'].mention}, faites votre choix :"
                ),
                color=discord.Color.gold()
            )
            vue_tour = TourBlackjackView(joueur_actuel=j["membre"])
            msg_tour = await channel.send(embed=embed_tour, view=vue_tour)

            await vue_tour.wait()

            try:
                await msg_tour.delete()
            except Exception:
                pass

            if vue_tour.decision == "hit":
                nouvelle_carte = paquet.pop()
                j["cartes"].append(nouvelle_carte)
                score_maj = calculer_score(j["cartes"])
                if score_maj > 21:
                    await channel.send(f"💥 **BUST !** {j['membre'].mention} tire `{nouvelle_carte}` et saute (**{score_maj}**).")
                    break
            else:
                await channel.send(f"🛑 **{j['membre'].display_name}** reste à **{score}**.")
                break

    # Tour de la Banque
    score_banque = calculer_score(cartes_banque)
    while score_banque < 17:
        cartes_banque.append(paquet.pop())
        score_banque = calculer_score(cartes_banque)

    banque_str = " ".join(cartes_banque)
    banque_bust = score_banque > 21

    # Bilan & Gains
    lignes_bilan = [
        f"🏦 **BANQUE :** {banque_str} ➔ **Total : {score_banque}** " + ("*(BUST !)*" if banque_bust else ""),
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
    ]

    for j in joueurs:
        score_j = calculer_score(j["cartes"])
        cartes_j = " ".join(j["cartes"])
        mise = j["mise"]

        if score_j > 21:
            bilan = f"🔴 **DÉFAITE** `(-{mise}j)`"
        elif banque_bust:
            bilan = f"🟢 **VICTOIRE !** `(+{mise}j)`"
        elif score_j > score_banque:
            bilan = f"🟢 **VICTOIRE !** `(+{mise}j)` *({score_j} vs {score_banque})*"
        elif score_j == score_banque:
            bilan = "🟡 **ÉGALITÉ (Push)** `(Mise remboursée)`"
        else:
            bilan = f"🔴 **DÉFAITE** `(-{mise}j)` *({score_j} vs {score_banque})*"

        lignes_bilan.append(f"▫️ **{j['membre'].display_name}** ({cartes_j} | Total **{score_j}**) : {bilan}")

    embed_resultats = discord.Embed(
        title="♠️ RÉSULTATS DE LA TABLE DE BLACKJACK",
        description="\n".join(lignes_bilan),
        color=discord.Color.gold()
    )

    vue_rejouer = RejouerBlackjackView()
    await channel.send(embed=embed_resultats, view=vue_rejouer)


@bot.tree.command(name="blackjack_table", description="Ouvre une table de Blackjack multijoueur avec mises personnalisées.")
@app_commands.check(est_orga_ou_admin)
async def blackjack_table(interaction: discord.Interaction):
    vue = InscriptionBlackjackView()
    embed = vue.generer_embed(temps=25)
    await interaction.response.send_message(embed=embed, view=vue)
    msg = await interaction.original_response()
    vue.message = msg
    asyncio.create_task(lancer_partie_blackjack(msg, vue))

# ========================================================
# BATTLE ROYALE CULTURE G — CODE INTÉGRAL & CORRIGÉ
# ========================================================

async def generer_question_culture_g_ia(
    theme: str = "général", 
    difficulte: str = "moyen", 
    questions_deja_posees: list[str] = None
) -> str:
    """Génère une question fermée inédite selon le thème, la difficulté et l'historique."""
    questions_deja_posees = questions_deja_posees or []

    consignes_difficulte = {
        "facile": "Question très accessible au grand public, évidente pour quelqu'un qui a des bases scolaires ou de culture pop. Évite les pièges ou les détails obscurs.",
        "moyen": "Question équilibrée nécessitant une bonne culture générale, ni triviale ni ultra-pointue.",
        "difficile": "Question exigeante, pointue, portant sur des faits précis, des records méconnus, des dates clés ou des détails historiques/scientifiques/artistiques poussés.",
        "expert": "Niveau d'érudition extrême, pièges techniques, détails oubliés ou faits très pointus réservés aux passionnés absolus."
    }
    guide_niveau = consignes_difficulte.get(difficulte.lower(), consignes_difficulte["moyen"])

    angles = [
        "insolite", "date ou record précis", "nom propre / personnage",
        "géographie / lieu", "oeuvre ou création", "statistique ou chiffre clé"
    ]
    angle_choisi = random.choice(angles)

    contexte_exclusion = ""
    if questions_deja_posees:
        liste_exclues = "\n".join([f"- {q}" for q in questions_deja_posees[-15:]])
        contexte_exclusion = (
            "\nINTERDICTION FORMELLE : Ne pose JAMAIS une question identique ou similaire à celles-ci :\n"
            f"{liste_exclues}\n"
        )

    prompt = (
        "Tu es l'arbitre d'un jeu télévisé de culture générale rapide.\n"
        f"Génère UNE SEULE question inédite et originale.\n"
        f"Thème principal : {theme}\n"
        f"Niveau de difficulté imposé : {difficulte.upper()} ({guide_niveau})\n"
        f"Angle spécifique du tour : {angle_choisi}\n"
        f"{contexte_exclusion}\n"
        "RÈGLES STRICTES :\n"
        "1. Question courte, directe et précise (1 phrase max).\n"
        "2. La réponse doit être un fait précis vérifiable (nom, pays, nombre, terme exact).\n"
        "3. Pas de QCM, pas de propositions.\n"
        "4. Renvoie UNIQUEMENT la question brute, sans guillemets, sans politesse ni mise en forme."
    )

    try:
        response = await asyncio.to_thread(
            gemini_client.models.generate_content,
            model=MODEL_NAME,
            contents=prompt,
            config={"temperature": 1.0}
        )
        texte = response.text.strip().replace('"', '')
        return texte
    except Exception:
        secours = {
            "facile": [
                "Quelle est la capitale de l'Italie ?",
                "Quel animal est le roi de la savane dans le dessin animé de Disney ?",
                "Combien de jours compte une année bissextile ?",
                "Quel est le plus grand océan de la planète ?"
            ],
            "moyen": [
                "Quel peintre a réalisé Les Nymphéas ?",
                "En quelle année le mur de Berlin est-il tombé ?",
                "Quel élément chimique a pour symbole Na ?",
                "Quel pays a remporté la Coupe du Monde de football en 1998 ?"
            ],
            "difficile": [
                "Quel traité a mis fin à la guerre de Trente Ans en 1648 ?",
                "Quelle est la capitale administrative de l'Afrique du Sud ?",
                "Quel gaz noble a pour numéro atomique 18 ?",
                "Qui a écrit le roman Le Guépard ?"
            ],
            "expert": [
                "Quel empereur byzantin a fait compiler le Corpus Juris Civilis au VIe siècle ?",
                "Quelle est la deuxième plus haute montagne d'Afrique après le Kilimandjaro ?",
                "Quel physicien a formulé le principe d'exclusion en mécanique quantique en 1925 ?",
                "En quelle année s'est déroulée la bataille navale de Lépante ?"
            ]
        }
        pool = secours.get(difficulte.lower(), secours["moyen"])
        restantes = [q for q in pool if q not in questions_deja_posees]
        return random.choice(restantes) if restantes else random.choice(pool)


async def arbitrer_reponse_culture_g_ia(question: str, reponse_joueur: str) -> tuple[bool, str]:
    """Vérifie si la réponse du joueur est correcte et extrait la réponse attendue."""
    prompt = (
        "Tu es l'arbitre officiel d'un jeu de culture générale.\n"
        f"QUESTION : \"{question}\"\n"
        f"RÉPONSE DU CANDIDAT : \"{reponse_joueur}\"\n\n"
        "DIRECTIVES D'ARBITRAGE :\n"
        "1. Accepte les fautes d'orthographe légères, les fautes de frappe ou les noms sans prénom si évidents.\n"
        "2. Sois factuel et impartial.\n\n"
        "FORMAT DE RÉPONSE STRICT (OBLIGATOIRE) :\n"
        "VALIDE: <OUI ou NON>\n"
        "REPONSE_ATTENDUE: <La bonne réponse exacte en 3-4 mots max>"
    )
    try:
        response = await asyncio.to_thread(
            gemini_client.models.generate_content,
            model=MODEL_NAME,
            contents=prompt
        )
        texte = response.text.strip()
        valide = "VALIDE: OUI" in texte.upper()

        bonne_rep = ""
        if "REPONSE_ATTENDUE:" in texte:
            bonne_rep = texte.split("REPONSE_ATTENDUE:", 1)[1].strip()
        else:
            bonne_rep = "Information non disponible"

        return valide, bonne_rep
    except Exception as e:
        return False, f"Erreur arbitrage : {e}"


class RejouerBattleCultureView(discord.ui.View):
    def __init__(self, joueurs_initiaux: list[discord.Member], theme: str, difficulte: str):
        super().__init__(timeout=60)
        self.joueurs_initiaux = joueurs_initiaux
        self.theme = theme
        self.difficulte = difficulte

    @discord.ui.button(label="🔄 Revanche (Mêmes joueurs)", style=discord.ButtonStyle.green)
    async def rejouer(self, interaction: discord.Interaction, button: discord.ui.Button):
        for item in self.children:
            item.disabled = True
        await interaction.response.edit_message(view=self)
        await interaction.channel.send(f"⚔️ **Revanche lancée pour les {len(self.joueurs_initiaux)} joueurs !**")
        asyncio.create_task(
            lancer_partie_battle_culture(interaction.channel, self.joueurs_initiaux, self.theme, self.difficulte)
        )

    @discord.ui.button(label="🚪 Quitter le jeu", style=discord.ButtonStyle.grey)
    async def quitter(self, interaction: discord.Interaction, button: discord.ui.Button):
        for item in self.children:
            item.disabled = True
        await interaction.response.edit_message(view=self)
        await interaction.channel.send("🏁 **Fin de la partie.** Merci aux participants !")


async def lancer_partie_battle_culture(
    channel: discord.TextChannel, 
    joueurs: list[discord.Member], 
    theme: str, 
    difficulte: str
):
    vies = {j.id: 2 for j in joueurs}
    ordre_joueurs = list(joueurs)
    random.shuffle(ordre_joueurs)
    numero_tour = 1
    questions_posees = []

    badge_diff = {
        "facile": "🟢 Facile",
        "moyen": "🟡 Moyen",
        "difficile": "🔴 Difficile",
        "expert": "🟣 Expert"
    }.get(difficulte.lower(), f"⚪ {difficulte.capitalize()}")

    recap_participants = "\n".join([f"▫️ {j.mention} : ❤️❤️" for j in ordre_joueurs])
    embed_intro = discord.Embed(
        title="⚔️ BATTLE ROYALE DE CULTURE G !",
        description=(
            f"👥 **{len(ordre_joueurs)} joueurs en lice :**\n{recap_participants}\n\n"
            f"📚 **Thème :** `{theme.capitalize()}`\n"
            f"⚙️ **Difficulté :** `{badge_diff}`\n"
            "⏱️ **20 secondes** par question pour le joueur désigné.\n"
            "💀 **2 vies chacun** : la dernière personne debout gagne !\n\n"
            f"👉 Première question pour **{ordre_joueurs[0].display_name}** dans 3 secondes..."
        ),
        color=discord.Color.gold()
    )
    await channel.send(embed=embed_intro)
    await asyncio.sleep(3)

    index = 0

    while sum(1 for v in vies.values() if v > 0) > 1:
        joueur_actif = ordre_joueurs[index % len(ordre_joueurs)]
        if vies[joueur_actif.id] <= 0:
            index += 1
            continue

        # 1. Génération de la question avec prise en compte de la difficulté
        question = await generer_question_culture_g_ia(theme, difficulte, questions_posees)
        questions_posees.append(question)

        now = datetime.datetime.now(datetime.timezone.utc)
        fin_ts = int((now + datetime.timedelta(seconds=20)).timestamp())

        lignes_scores = []
        for j in ordre_joueurs:
            if vies[j.id] > 0:
                curseur = "👉 " if j.id == joueur_actif.id else ""
                lignes_scores.append(f"{curseur}**{j.display_name}** : {'❤️' * vies[j.id]}")
            else:
                lignes_scores.append(f"~~{j.display_name}~~ : 💀")

        embed_q = discord.Embed(
            title=f"📋 TOUR #{numero_tour} — AU TOUR DE : {joueur_actif.display_name.upper()}",
            description=(
                f"# {question}\n\n"
                f"⚙️ Niveau : `{badge_diff}`\n\n"
                f"📊 **État des joueurs :**\n" + "\n".join(lignes_scores) + "\n\n"
                f"⏳ **Fin du chrono :** <t:{fin_ts}:R> *(20s)*\n"
                f"*(Seul {joueur_actif.mention} doit répondre ici)*"
            ),
            color=discord.Color.blue()
        )
        msg_q = await channel.send(content=joueur_actif.mention, embed=embed_q)

        def check_msg(m: discord.Message):
            return m.channel.id == channel.id and m.author.id == joueur_actif.id and not m.content.startswith(("/", "!"))

        reponse_donnee = None
        temps_ecoule = False

        try:
            reponse_msg = await bot.wait_for("message", timeout=20.0, check=check_msg)
            reponse_donnee = reponse_msg.content.strip()
        except asyncio.TimeoutError:
            temps_ecoule = True

        # 2. Arbitrage Gemini
        if temps_ecoule or not reponse_donnee:
            vies[joueur_actif.id] -= 1
            if vies[joueur_actif.id] <= 0:
                desc = f"🛑 **Temps écoulé !** {joueur_actif.mention} n'a plus de cœur et est **ÉLIMINÉ** 💀 !"
            else:
                desc = f"🛑 **Temps écoulé !** {joueur_actif.mention} perd 1 cœur ({'❤️' * vies[joueur_actif.id]})."

            await channel.send(embed=discord.Embed(title="⏰ HORS DÉLAI !", description=desc, color=discord.Color.red()))
        else:
            valide, bonne_rep = await arbitrer_reponse_culture_g_ia(question, reponse_donnee)

            if valide:
                embed_rep = discord.Embed(
                    title="✅ BONNE RÉPONSE !",
                    description=f"💬 **Réponse :** `{reponse_donnee}`\n\nBien joué {joueur_actif.mention}, tes cœurs sont préservés !",
                    color=discord.Color.green()
                )
                await channel.send(embed=embed_rep)
            else:
                vies[joueur_actif.id] -= 1
                if vies[joueur_actif.id] <= 0:
                    desc_echec = (
                        f"💬 **Ta réponse :** `{reponse_donnee}`\n"
                        f"📖 **Bonne réponse :** **{bonne_rep}**\n\n"
                        f"💀 {joueur_actif.mention} perd son dernier cœur et est **ÉLIMINÉ DU JEU** !"
                    )
                else:
                    desc_echec = (
                        f"💬 **Ta réponse :** `{reponse_donnee}`\n"
                        f"📖 **Bonne réponse :** **{bonne_rep}**\n\n"
                        f"❌ {joueur_actif.mention} perd 1 cœur ({'❤️' * vies[joueur_actif.id]})."
                    )

                embed_echec = discord.Embed(title="❌ ERREUR !", description=desc_echec, color=discord.Color.red())
                await channel.send(embed=embed_echec)

        index += 1
        numero_tour += 1
        await asyncio.sleep(3)

    # 3. Fin et annonce du vainqueur
    gagnant_id = next(uid for uid, vie in vies.items() if vie > 0)
    gagnant = next(j for j in ordre_joueurs if j.id == gagnant_id)

    embed_victoire = discord.Embed(
        title="👑 VICTOIRE DE LA BATTLE ROYALE !",
        description=(
            f"🏆 **{gagnant.mention} est le dernier survivant et remporte la partie !**\n\n"
            f"⚙️ Difficulté jouée : `{badge_diff}`\n"
            f"❤️ Vies restantes : `{'❤️' * vies[gagnant.id]}`\n"
            f"🎯 Nombre de questions disputées : `{numero_tour - 1}`"
        ),
        color=discord.Color.gold()
    )
    embed_victoire.set_thumbnail(url=gagnant.display_avatar.url)

    vue_fin = RejouerBattleCultureView(joueurs, theme, difficulte)
    await channel.send(embed=embed_victoire, view=vue_fin)


@bot.tree.command(
    name="battle_culture",
    description="Lance une Battle Royale de culture G multijoueur (2 à 8 joueurs, tour par tour, 2 vies)."
)
@app_commands.describe(
    theme="Thème des questions (ex: Football, Cinéma, Histoire, Géographie, Général...)",
    difficulte="Niveau de difficulté des questions posées",
    joueur_1="1er joueur (obligatoire)",
    joueur_2="2ème joueur (obligatoire)",
    joueur_3="3ème joueur (optionnel)",
    joueur_4="4ème joueur (optionnel)",
    joueur_5="5ème joueur (optionnel)",
    joueur_6="6ème joueur (optionnel)",
    joueur_7="7ème joueur (optionnel)",
    joueur_8="8ème joueur (optionnel)"
)
@app_commands.choices(difficulte=[
    app_commands.Choice(name="🟢 Facile (Accessible à tous)", value="facile"),
    app_commands.Choice(name="🟡 Moyen (Équilibré)", value="moyen"),
    app_commands.Choice(name="🔴 Difficile (Pointu)", value="difficile"),
    app_commands.Choice(name="🟣 Expert (Pour les spécialistes)", value="expert")
])
@app_commands.check(est_orga_ou_admin)
async def battle_culture(
    interaction: discord.Interaction,
    theme: str,
    difficulte: app_commands.Choice[str],
    joueur_1: discord.Member,
    joueur_2: discord.Member,
    joueur_3: discord.Member = None,
    joueur_4: discord.Member = None,
    joueur_5: discord.Member = None,
    joueur_6: discord.Member = None,
    joueur_7: discord.Member = None,
    joueur_8: discord.Member = None
):
    candidats = [j for j in [joueur_1, joueur_2, joueur_3, joueur_4, joueur_5, joueur_6, joueur_7, joueur_8] if j is not None]
    uniques = list({j.id: j for j in candidats}.values())

    if any(j.bot for j in uniques):
        await interaction.response.send_message("❌ Impossible d'inclure des bots dans la partie.", ephemeral=True)
        return

    if len(uniques) < 2:
        await interaction.response.send_message("❌ Il faut au minimum 2 joueurs distincts pour lancer la partie.", ephemeral=True)
        return

    mentions = ", ".join([j.mention for j in uniques])
    await interaction.response.send_message(
        f"⚔️ **Battle Royale lancée avec {len(uniques)} joueurs :** {mentions}\n"
        f"📚 Thème : `{theme}` | ⚙️ Difficulté : `{difficulte.name}`",
        ephemeral=True
    )

    asyncio.create_task(lancer_partie_battle_culture(interaction.channel, uniques, theme, difficulte.value))

GRILLES_SECOURS = [
    {
        "groupes": [
            {"lien": "Mots contenant un chiffre romain caché", "indices": ["DIVIN", "CIVIL", "MIXTE", "CLIMAT"]},
            {"lien": "Stations de métro parisien portant un nom de scientifique", "indices": ["PASTEUR", "CURIE", "VOLTA", "AMPERE"]},
            {"lien": "Grandes familles nobles dans Game of Thrones", "indices": ["STARK", "BOLTON", "TULLY", "ARRYN"]},
            {"lien": "Gaz nobles (gaz rares)", "indices": ["RADON", "XENON", "NEON", "ARGON"]}
        ]
    },
    {
        "groupes": [
            {"lien": "Pays frontaliers de l'Allemagne", "indices": ["POLOGNE", "DANEMARK", "SUISSE", "AUTRICHE"]},
            {"lien": "Acteurs ayant incarné James Bond au cinéma", "indices": ["MOORE", "CONNERY", "CRAIG", "BROSNAN"]},
            {"lien": "Termes avec un double sens monétaire (argot)", "indices": ["BALLE", "BRIQUE", "SAC", "BATON"]},
            {"lien": "Titres d'albums cultes des Beatles", "indices": ["HELP", "REVOLVER", "ABBEY", "LET IT BE"]}
        ]
    },
    {
        "groupes": [
            {"lien": "Capitales européennes situées sur le Danube", "indices": ["VIENNE", "BRATISLAVA", "BUDAPEST", "BELGRADE"]},
            {"lien": "Prénoms féminins qui sont aussi des marques automobiles", "indices": ["MERCEDES", "ALFA", "LOTUS", "ZOE"]},
            {"lien": "Mots finissant par le son [O] sans la lettre O", "indices": ["CHAPEAU", "ASSAUT", "HERAUT", "FLAMBEAU"]},
            {"lien": "Villes ayant accueilli les Jeux Olympiques d'hiver", "indices": ["CHAMONIX", "SOCHI", "TURIN", "CALGARY"]}
        ]
    },
    {
        "groupes": [
            {"lien": "Termes de tennis pouvant désigner un vêtement ou accessoire", "indices": ["FILET", "MANCHE", "JUPE", "BANDEAU"]},
            {"lien": "Présidents américains assassinés en fonction", "indices": ["LINCOLN", "GARFIELD", "MCKINLEY", "KENNEDY"]},
            {"lien": "Satellites naturels de Jupiter", "indices": ["EUROPE", "IO", "GANYMEDE", "CALLISTO"]},
            {"lien": "Mots français prenant un X au pluriel", "indices": ["BIJOU", "CAILLOU", "CHOU", "GENOU"]}
        ]
    }
]

async def generer_mur_only_connect_ia(theme: str = "culture générale", difficulte: str = "difficile") -> dict:
    """Génère un mur Only Connect cohérent, vérifiable et sans faux liens."""
    banque_types = [
        "Cinéma & Séries (titres avec un chiffre, rôles d'un même acteur, oscars)",
        "Géographie & Villes (capitales insulaires, villes fluviales, états limitrophes)",
        "Histoire & Mythologie (batailles célèbres, souverains, traités historiques)",
        "Sport & Jeux (vainqueurs de grand chelem, clubs avec un animal sur le logo, pièces d'échecs)",
        "Langue française (mots avec une particularité orthographique réelle, expressions avec une couleur)",
        "Musique & Art (peintres célèbres, instruments à cordes, mouvements artistiques)",
        "Sciences & Nature (éléments chimiques, constellations, félins, satellites naturels)"
    ]
    types_suggeres = random.sample(banque_types, 3)
    graine = uuid.uuid4().hex[:6]

    prompt = (
        "Tu es le concepteur en chef de l'émission télévisée 'Only Connect'.\n"
        "Génère un Connecting Wall (Mur de 16 indices en 4 groupes de 4) en français.\n"
        f"Graine d'aléa : {graine} | Thème global : {theme} | Difficulté : {difficulte.upper()}\n\n"
        "RÈGLES ABSOLUES DE COHÉRENCE :\n"
        "1. Tout lien doit être FACTUEL, VRAI et VÉRIFIABLE (aucun anagramme inventé ou faux lien phonétique).\n"
        "2. Pas de catégories trop simples ('Couleurs', 'Animaux', 'Fruits').\n"
        "3. Chaque case contient 1 ou 2 mots max.\n"
        "4. Inclus des pièges croisés légitimes (des mots pouvant a priori convenir à plusieurs catégories).\n\n"
        f"Domaines inspirants : {', '.join(types_suggeres)}.\n\n"
        "FORMAT STRICT (JSON BRUT UNIQUEMENT) :\n"
        "{\n"
        '  "groupes": [\n'
        '    {"lien": "Description indiscutable du lien 1", "indices": ["Mot1", "Mot2", "Mot3", "Mot4"]},\n'
        '    {"lien": "Description indiscutable du lien 2", "indices": ["Mot5", "Mot6", "Mot7", "Mot8"]},\n'
        '    {"lien": "Description indiscutable du lien 3", "indices": ["Mot9", "Mot10", "Mot11", "Mot12"]},\n'
        '    {"lien": "Description indiscutable du lien 4", "indices": ["Mot13", "Mot14", "Mot15", "Mot16"]}\n'
        "  ]\n"
        "}"
    )

    try:
        response = await asyncio.to_thread(
            gemini_client.models.generate_content,
            model=MODEL_NAME,
            contents=prompt,
            config={
                "response_mime_type": "application/json",
                "temperature": 0.7
            }
        )
        data = json.loads(response.text.strip())
        groupes = data.get("groupes", [])
        if len(groupes) == 4 and all(len(g.get("indices", [])) == 4 for g in groupes):
            return data
    except Exception as e:
        print(f"❌ Erreur parsing Only Connect : {e}")

    return random.choice(GRILLES_SECOURS)


async def arbitrer_lien_only_connect_ia(lien_attendu: str, explication_joueur: str) -> tuple[bool, str]:
    """Arbitre l'explication donnée par le joueur par rapport au lien attendu."""
    prompt = (
        "Tu es l'arbitre officiel de l'émission 'Only Connect'.\n"
        f"LIEN LOGIQUE ATTENDU : \"{lien_attendu}\"\n"
        f"EXPLICATION DONNÉE PAR LE JOUEUR : \"{explication_joueur}\"\n\n"
        "RÈGLES D'ARBITRAGE :\n"
        "1. L'explication doit cerner la particularité du lien (rejette 'des choses connues', 'des mots').\n"
        "2. Accepte si le cœur de l'idée est exact, même formulé différemment.\n\n"
        "FORMAT STRICT (OBLIGATOIRE) :\n"
        "VALIDE: <OUI ou NON>\n"
        "COMMENTAIRE: <Bref commentaire justificatif en 1 phrase>"
    )
    try:
        response = await asyncio.to_thread(
            gemini_client.models.generate_content,
            model=MODEL_NAME,
            contents=prompt
        )
        texte = response.text.strip()
        valide = "VALIDE: OUI" in texte.upper()
        commentaire = ""
        if "COMMENTAIRE:" in texte:
            commentaire = texte.split("COMMENTAIRE:", 1)[1].strip()
        return valide, commentaire
    except Exception as e:
        return False, f"Erreur arbitrage : {e}"


class ExplicationLienModal(discord.ui.Modal):
    def __init__(self, vue_mur, groupe_identifie: dict):
        super().__init__(title="QUEL EST LE POINT COMMUN ?")
        self.vue_mur = vue_mur
        self.groupe_identifie = groupe_identifie

        self.explication_input = discord.ui.TextInput(
            label="Quel lien unit ces 4 indices ?",
            placeholder="Ex: Capitales sur le Danube, acteurs de James Bond...",
            min_length=3,
            max_length=150,
            required=True
        )
        self.add_item(self.explication_input)

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer()
        proposition = self.explication_input.value.strip()

        # Le groupe de 4 est valide : on le valide définitivement sur la grille (+1 pt de groupe)
        self.vue_mur.groupes_restants.remove(self.groupe_identifie)
        self.vue_mur.groupes_trouves.append(self.groupe_identifie)
        self.vue_mur.points += 1  # 1 point acquis pour avoir trouvé les 4 bons éléments
        self.vue_mur.selection_actuelle.clear()

        # Verrouillage en vert des boutons du groupe
        for child in self.vue_mur.children:
            if isinstance(child, OnlyConnectBouton) and child.indice in self.groupe_identifie["indices"]:
                child.style = discord.ButtonStyle.success
                child.disabled = True

        # Arbitrage de l'explication pour le bonus de points
        valide, avis = await arbitrer_lien_only_connect_ia(self.groupe_identifie["lien"], proposition)

        if valide:
            self.vue_mur.points += 2  # +2 points supplémentaires pour le thème
            await interaction.channel.send(
                f"🎯 **GROUPE ET THÈME PARFAITS (+3 pts au total) !**\n"
                f"🔗 **Thème validé :** {self.groupe_identifie['lien']}\n"
                f"💬 *Explication acceptée : « {proposition} »*"
            )
        else:
            await interaction.channel.send(
                f"🟡 **GROUPE CORRECT (+1 pt), MAIS THÈME REFUSÉ !**\n"
                f"Tu marques **1 point** pour avoir identifié les 4 éléments ensemble.\n"
                f"🔗 **Le vrai lien était :** **{self.groupe_identifie['lien']}**\n"
                f"*(Ton explication « {proposition} » n'était pas assez précise)*"
            )

        await self.vue_mur.actualiser_affichage()
        await self.vue_mur.verifier_fin_de_partie()


class OnlyConnectBouton(discord.ui.Button):
    def __init__(self, indice: str, custom_id: str, row: int):
        super().__init__(label=indice, style=discord.ButtonStyle.secondary, custom_id=custom_id, row=row)
        self.indice = indice

    async def callback(self, interaction: discord.Interaction):
        vue: OnlyConnectMurView = self.view

        if interaction.user.id != vue.joueur_actif.id:
            await interaction.response.send_message("⛔ Ce n'est pas ton tour de manipuler le mur !", ephemeral=True)
            return

        if self.indice in vue.selection_actuelle:
            vue.selection_actuelle.remove(self.indice)
            self.style = discord.ButtonStyle.secondary
        else:
            if len(vue.selection_actuelle) >= 4:
                await interaction.response.send_message("⚠️ Tu as déjà 4 indices sélectionnés !", ephemeral=True)
                return
            vue.selection_actuelle.append(self.indice)
            self.style = discord.ButtonStyle.primary

        # 4 indices sélectionnés : vérification
        if len(vue.selection_actuelle) == 4:
            groupe_valide = None
            selection_set = set(vue.selection_actuelle)

            for g in vue.groupes_restants:
                if set(g["indices"]) == selection_set:
                    groupe_valide = g
                    break

            if groupe_valide:
                # Ouvre le modal pour tenter de trouver le thème
                await interaction.response.send_modal(ExplicationLienModal(vue, groupe_valide))
                return
            else:
                # Mauvais groupe de 4 : perte d'une vie
                vue.vies -= 1
                mauvais = list(vue.selection_actuelle)
                vue.selection_actuelle.clear()

                for child in vue.children:
                    if isinstance(child, OnlyConnectBouton) and child.indice in mauvais:
                        child.style = discord.ButtonStyle.secondary

                if vue.vies <= 0:
                    await interaction.response.edit_message(embed=vue.generer_embed(), view=vue)
                    await interaction.channel.send("💥 **Plus aucune vie ! Le mur se verrouille.**")
                    await vue.reveler_solutions()
                    return
                else:
                    await interaction.response.edit_message(embed=vue.generer_embed(), view=vue)
                    await interaction.followup.send(
                        f"❌ Ces 4 éléments ne forment aucun groupe ! Vies restantes : {'❤️' * vue.vies}",
                        ephemeral=True
                    )
                    return

        await interaction.response.edit_message(view=vue)


class OnlyConnectMurView(discord.ui.View):
    def __init__(self, data_mur: dict, joueur_actif: discord.Member, difficulte: str, fin_timestamp: int):
        super().__init__(timeout=300)  # 5 minutes
        self.data_mur = data_mur
        self.joueur_actif = joueur_actif
        self.difficulte = difficulte
        self.fin_timestamp = fin_timestamp
        self.groupes_restants = list(data_mur["groupes"])
        self.groupes_trouves = []
        self.selection_actuelle = []
        self.vies = 5  # 5 Vies
        self.points = 0
        self.message = None

        tous_indices = []
        for g in data_mur["groupes"]:
            tous_indices.extend(g["indices"])
        random.shuffle(tous_indices)

        for idx, mot in enumerate(tous_indices):
            self.add_item(OnlyConnectBouton(indice=mot, custom_id=f"oc_{idx}", row=idx // 4))

    def generer_embed(self) -> discord.Embed:
        badge_diff = {
            "moyen": "🟡 Moyen",
            "difficile": "🔴 Difficile",
            "diabolique": "🟣 Diabolique"
        }.get(self.difficulte.lower(), "🔴 Difficile")

        embed = discord.Embed(
            title="🧩 ONLY CONNECT — LE MUR DE CONNEXIONS",
            description=(
                f"👤 **Candidat :** {self.joueur_actif.mention}\n"
                f"⚙️ **Difficulté :** `{badge_diff}`\n"
                f"⏳ **Temps restant :** <t:{self.fin_timestamp}:R> *(5 minutes)*\n"
                f"❤️ **Vies :** {'❤️' * self.vies if self.vies > 0 else '💀'}\n"
                f"🏆 **Score actuel :** `{self.points} / 12 points`\n\n"
                "👉 Sélectionne 4 indices formant un groupe.\n"
                "*(+1 pt pour le groupe de 4 trouvé + 2 pts bonus si le thème est deviné)*\n"
                "━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
            ),
            color=discord.Color.dark_purple()
        )
        if self.groupes_trouves:
            lignes = [f"🟢 **{g['lien']} :** {', '.join(g['indices'])}" for g in self.groupes_trouves]
            embed.add_field(name="✅ Groupes Résolus", value="\n".join(lignes), inline=False)
        return embed

    async def actualiser_affichage(self):
        if self.message:
            try:
                await self.message.edit(embed=self.generer_embed(), view=self)
            except Exception:
                pass

    async def on_timeout(self):
        await self.message.channel.send(f"⏰ **TEMPS ÉCOULÉ !** Les 5 minutes sont terminées pour {self.joueur_actif.mention}.")
        await self.reveler_solutions()

    async def verifier_fin_de_partie(self):
        # Si 3 groupes ont été trouvés, le 4ème se résout par déduction (+1 pt pour les 4 éléments)
        if len(self.groupes_restants) == 1:
            dernier = self.groupes_restants.pop(0)
            self.groupes_trouves.append(dernier)
            self.points += 1

            for child in self.children:
                if isinstance(child, OnlyConnectBouton) and child.indice in dernier["indices"]:
                    child.style = discord.ButtonStyle.success
                    child.disabled = True

            await self.actualiser_affichage()
            await self.message.channel.send(
                f"🔓 **Dernier groupe résolu par déduction (+1 pt) !**\n"
                f"Indices : `{', '.join(dernier['indices'])}`\n"
                f"🔗 Thème associé : **{dernier['lien']}**"
            )

        if len(self.groupes_restants) == 0:
            for child in self.children:
                child.disabled = True
            await self.actualiser_affichage()

            # Bonus de grand chelem si le score est de 10 ou plus
            bonus = 2 if self.points >= 10 else 0
            self.points += bonus

            desc_fin = (
                f"👑 **Mur résolu par {self.joueur_actif.mention} !**\n\n"
                f"🏆 **Score final : {self.points} / 12 points** " + ("*(Bonus parfait de +2 pts inclus !)*" if bonus else "")
            )
            embed_fin = discord.Embed(title="🎉 FIN DU MUR ONLY CONNECT", description=desc_fin, color=discord.Color.gold())
            await self.message.channel.send(embed=embed_fin)
            self.stop()

    async def reveler_solutions(self):
        for child in self.children:
            child.disabled = True
        try:
            await self.message.edit(view=self)
        except Exception:
            pass

        solutions = [f"▫️ **{g['lien']} :** {', '.join(g['indices'])}" for g in self.data_mur["groupes"]]
        embed_sol = discord.Embed(
            title="📖 SOLUTIONS OFFICIELLES DU MUR",
            description="Voici l'ensemble des connexions qu'il fallait déduire :\n\n" + "\n".join(solutions) + f"\n\nScore final : **{self.points} points**.",
            color=discord.Color.red()
        )
        await self.message.channel.send(embed=embed_sol)
        self.stop()


# ========================================================
# COMMANDE SLASH ONLY CONNECT
# ========================================================

@bot.tree.command(
    name="only_connect",
    description="Lance un mur Only Connect (16 indices, 4 groupes, 5 vies, 5 minutes de jeu)."
)
@app_commands.describe(
    joueur="Le candidat au pupitre",
    difficulte="Complexité des connexions",
    theme="Thème global (ex: Culture générale, Sport, Cinéma, Géographie...)"
)
@app_commands.choices(difficulte=[
    app_commands.Choice(name="🟡 Moyen (Accessible, pièges légers)", value="moyen"),
    app_commands.Choice(name="🔴 Difficile (Style émission, pièges croisés)", value="difficile"),
    app_commands.Choice(name="🟣 Diabolique (Liens obscurs, très pointu)", value="diabolique")
])
@app_commands.check(est_orga_ou_admin)
async def only_connect(
    interaction: discord.Interaction, 
    joueur: discord.Member, 
    difficulte: app_commands.Choice[str], 
    theme: str = "culture générale"
):
    await interaction.response.defer()

    if joueur.bot:
        await interaction.followup.send("❌ Un bot ne peut pas jouer.", ephemeral=True)
        return

    data_mur = await generer_mur_only_connect_ia(theme=theme, difficulte=difficulte.value)
    if not data_mur:
        await interaction.followup.send("❌ Échec de génération de la grille.", ephemeral=True)
        return

    now = datetime.datetime.now(datetime.timezone.utc)
    fin_timestamp = int((now + datetime.timedelta(minutes=5)).timestamp())

    vue_mur = OnlyConnectMurView(
        data_mur=data_mur, 
        joueur_actif=joueur, 
        difficulte=difficulte.value, 
        fin_timestamp=fin_timestamp
    )
    msg = await interaction.followup.send(
        content=f"🧩 **Mur Only Connect préparé pour {joueur.mention} !** (Niveau : `{difficulte.name}`)",
        embed=vue_mur.generer_embed(),
        view=vue_mur
    )
    vue_mur.message = msg

# ========================================================
# MODULE : PRÉPARATIF CONSEIL (RÉCAPS SEMAINE + ANALYSE 24H)
# ========================================================

CHAN_PREPARATIF_CONSEIL_ID = 1551027822925971536
DERNIER_LUNDI_CONSEIL = None


async def recuperer_recaps_journaliers_archives(guild: discord.Guild, jours: int = 7) -> str:
    """Lit les anciens journaux quotidiens postés dans RECAP_CHANNEL_ID."""
    salon_recap = guild.get_channel(RECAP_CHANNEL_ID)
    if not salon_recap:
        return ""

    now = datetime.datetime.now(datetime.timezone.utc)
    limite = now - datetime.timedelta(days=jours)
    recaps = []

    try:
        async for m in salon_recap.history(limit=50, after=limite, oldest_first=True):
            contenu = ""
            if m.embeds:
                for emb in m.embeds:
                    morceaux = [emb.title or "", emb.description or ""]
                    for f in emb.fields:
                        morceaux.append(f"{f.name}: {f.value}")
                    contenu += "\n".join([t for t in morceaux if t])
            elif m.content.strip():
                contenu = m.clean_content

            if contenu.strip():
                date_post = m.created_at.strftime("%d/%m")
                recaps.append(f"--- [RÉCAP ARCHIVÉ DU {date_post}] ---\n{contenu}")
    except Exception as e:
        print(f"⚠️ Erreur lecture archives récaps : {e}")

    return "\n\n".join(recaps)


async def recuperer_discussions_recentes_24h(guild: discord.Guild) -> str:
    """Scanne les salons de jeu sur les dernières 24h (comme pour le récap quotidien)."""
    maintenant_utc = datetime.datetime.now(datetime.timezone.utc)
    il_y_a_24h = maintenant_utc - datetime.timedelta(hours=24)
    morceaux = []

    for c in guild.text_channels:
        # Exclusion des salons orga, logs, annonces ou archives
        nom_low = c.name.lower()
        if any(banni in nom_low for banni in ["log", "bot", "orga", "staff", "admin", "annonces", "reglement"]):
            continue

        try:
            msgs_salon = []
            async for m in c.history(limit=120, after=il_y_a_24h, oldest_first=True):
                if m.author.bot or not m.content.strip() or m.content.startswith(("/", "!")):
                    continue
                msgs_salon.append(f"{m.author.display_name}: {m.clean_content}")

            if msgs_salon:
                morceaux.append(f"### SALON #{c.name} (Dernières 24h) :\n" + "\n".join(msgs_salon[-60:]))
        except Exception:
            continue

    return "\n\n".join(morceaux)


async def generer_briefing_conseil_ia(nom_tribu: str, archives_semaine: str, activite_24h: str) -> str:
    """Génère le dossier Denis Brogniart avec des questions ouvertes, immersives et innovantes."""
    prompt = (
        "Tu es Denis Brogniart, le présentateur légendaire de Koh-Lanta, réputé pour son sens psychologique aiguisé.\n"
        "Ce soir à 20h a lieu le Conseil d'Immunité d'une tribu après une défaite.\n"
        "Le jeu se déroule sur Discord (alliances en MP, complots en vocal, faux-semblants sur les salons de camp).\n\n"
        f"TRIBU AU CONSEIL : {nom_tribu}\n\n"
        "DOSSIER 1 — ARCHIVES DES JOURNAUX QUOTIDIENS DES 7 DERNIERS JOURS :\n\"\"\"\n"
        f"{archives_semaine or 'Pas d\'archives disponibles pour les jours précédents.'}\n\"\"\"\n\n"
        "DOSSIER 2 — ACTIVITÉ & COMPLOTS DES DERNIÈRES 24 HEURES :\n\"\"\"\n"
        f"{activite_24h or 'Calme plat ou tractations discrètes ces dernières 24h.'}\n\"\"\"\n\n"
        "MISSION POUR L'ORGANISATION :\n"
        "Rédige la note de cadrage stratégique du Conseil de ce soir.\n\n"
        "STRUCTURE DU RAPPORT :\n"
        "1. 🔥 DYNAMIQUE GLOBALE SUR 7 JOURS\n"
        "   - Synthèse de la semaine : trajectoire de la tribu, fatigue, lignes de fracture ou désillusions.\n\n"
        "2. ⚡ L'ACCÉLÉRATION DU JOUR J (DERNIÈRES 24H)\n"
        "   - Ce qui s'est tramé aujourd'hui : panique de dernière minute, hésitations, ambiances feutrées.\n\n"
        "3. ⚖️ TENDANCES DE VOTE & ZONES D'OMBRE\n"
        "   - Les scénarios probables pour les orgas, tout en préservant le doute jusqu'à l'urne.\n\n"
        "4. 🎙️ 5 QUESTIONS CLÉS À POSER AU CONSEIL (DIRECTIVES ESSENTIELLES)\n"
        "   Innove et imagine 5 questions marquantes, originales et percutantes qui sonnent 100% Denis Brogniart.\n"
        "   GARDES-FOUS IMPÉRATIFS :\n"
        "   - AUCUN SPOIL : N'accuse personne nommément, ne mentionne pas d'alliance explicite entendue en privé et ne révèle aucun plan de vote.\n"
        "   - QUESTIONS OUVERTES & SUGGESTIVES : Les questions doivent forcer les candidats à s'interroger, à douter de leurs certitudes et à se regarder entre eux.\n"
        "   - DIVERSITÉ DES ANGLES : Varie les cibles (au capitaine, à la tribu dans son ensemble, à ceux qui se croient à l'abri, sur la frontière entre jeu individuel et collectif, sur le poids des promesses faites sur le camp...).\n"
        "   - Le but est d'installer une vraie tension dramatique sans jamais donner aux candidats d'indices sur ce qui va se passer au dépouillement.\n\n"
        "Ton : Solennel, incisif, psychologique et immersif."
    )

    try:
        response = await asyncio.to_thread(
            gemini_client.models.generate_content,
            model=MODEL_NAME,
            contents=prompt,
            config={
                "temperature": 0.85  # Température relevée pour encourager des formulations fraîches et innovantes
            }
        )
        return response.text.strip()
    except Exception as e:
        return f"❌ Erreur lors de la génération du briefing : {e}"


async def executer_preparatif_conseil(guild: discord.Guild, nom_tribu: str = "Tribu au Conseil"):
    """Exécute la chaîne : lecture archives 7j + analyse 24h + rédaction Denis Brogniart."""
    chan_dest = guild.get_channel(CHAN_PREPARATIF_CONSEIL_ID)
    if not chan_dest:
        print(f"❌ Salon préparatif conseil introuvable (ID: {CHAN_PREPARATIF_CONSEIL_ID})")
        return

    print("📚 Lecture des récaps archivés de la semaine...")
    archives_semaine = await recuperer_recaps_journaliers_archives(guild, jours=7)

    print("🔍 Analyse à chaud des discussions des dernières 24h...")
    activite_24h = await recuperer_discussions_recentes_24h(guild)

    print("✍️ Rédaction du dossier par Denis Brogniart...")
    briefing = await generer_briefing_conseil_ia(
        nom_tribu=nom_tribu,
        archives_semaine=archives_semaine,
        activite_24h=activite_24h
    )

    now_paris = datetime.datetime.now(ZoneInfo("Europe/Paris"))
    date_formatee = now_paris.strftime("%d/%m/%Y")

    embed_intro = discord.Embed(
        title=f"🔥 DOSSIER CONSEIL — {nom_tribu.upper()}",
        description=(
            f"📅 **Lundi {date_formatee} (20h00)**\n"
            "📊 **Sources croisées :**\n"
            "▫️ Journaux stratégiques des 7 derniers jours\n"
            "▫️ Analyse en direct des salons textuels (dernières 24h)"
        ),
        color=discord.Color.dark_red()
    )
    embed_intro.set_footer(text="Dossier confidentiel Organisation & Staff • Style Denis Brogniart")
    await chan_dest.send(embed=embed_intro)

    # Découpage si > 2000 caractères
    if len(briefing) <= 1900:
        await chan_dest.send(briefing)
    else:
        parties = briefing.split("\n\n")
        tampon = ""
        for p in parties:
            if len(tampon) + len(p) + 2 > 1900:
                await chan_dest.send(tampon)
                tampon = p + "\n\n"
            else:
                tampon += p + "\n\n"
        if tampon.strip():
            await chan_dest.send(tampon)


@bot.tree.command(
    name="preparatif_conseil",
    description="Génère le dossier du Conseil (archives 7j + analyse 24h en direct)."
)
@app_commands.describe(nom_tribu="Nom de la tribu au conseil (ex: Tribu Rouge, Tribu Jaune...)")
@app_commands.check(est_orga_ou_admin)
async def preparatif_conseil_cmd(interaction: discord.Interaction, nom_tribu: str = "Tribu au Conseil"):
    await interaction.response.defer(ephemeral=True)
    await executer_preparatif_conseil(guild=interaction.guild, nom_tribu=nom_tribu)
    await interaction.followup.send(
        f"✅ Dossier du conseil généré dans <#{CHAN_PREPARATIF_CONSEIL_ID}> !",
        ephemeral=True
    )
# ========================================================
# MODULE : DÉPOUILLEMENT AU TEMPO KOH-LANTA (FICHIERS JPEG)
# ========================================================

import os
import io
import json
import asyncio
import random
from collections import Counter
import aiohttp
from PIL import Image, ImageDraw, ImageFont, ImageOps, ImageFilter
import discord
from discord import app_commands

# Chemins des images locales
CHEMIN_PARCHEMIN_JPEG = "parchemin_vierge.jpeg"
CHEMIN_BRASIER_JPEG = "brasier.jpeg"

# ID du salon Discord où sont postées les présentations / fiches des candidats
CHAN_PRESENTATION_ID = 1545479374608793652

# Mémoire des sessions en cours : { channel_id: dict }
SESSIONS_CONSEIL = {}


# --------------------------------------------------------
# 1. VISUELS, POLICES ET PRÉ-GÉNÉRATION DES NOMS
# --------------------------------------------------------

def charger_police(taille: int):
    """Charge une police Serif/Bold système ou la police par défaut."""
    chemins_possibles = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf",
        "/usr/share/fonts/truetype/freefont/FreeSerifBold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSerif-Bold.ttf",
        "C:\\Windows\\Fonts\\georgiab.ttf",
        "C:\\Windows\\Fonts\\timesbd.ttf",
        "/Library/Fonts/Georgia Bold.ttf",
        "/System/Library/Fonts/Times.ttc"
    ]
    for p in chemins_possibles:
        if os.path.exists(p):
            try:
                return ImageFont.truetype(p, taille)
            except Exception:
                continue
    return ImageFont.load_default()


async def pregenerer_variantes_equipe_ia(membres: list[discord.Member]) -> dict[int, list[str]]:
    """Génère en une passe un stock diversifié (vrai nom + fautes cultes de KL) mélangé aléatoirement."""
    liste_noms = [f"{m.id}: {m.display_name}" for m in membres]
    prompt = (
        "Tu es un aventurier sur le camp de Koh-Lanta écrivant des bulletins de vote dans l'urne.\n"
        "Pour chaque candidat, donne une liste de 10 orthographes TRÈS DIVERSIFIÉES :\n"
        "- 7 fois la VRAIE orthographe exacte et propre.\n"
        "- 1 variante phonétique simple (ex: Jimmy -> JIMI, Claude -> CLOD).\n"
        "- 1 variantes bien bancales/cultes de Koh-Lanta (ex: DJIMY, KLODE, TÉHÉYOURA, GREGOAR).\n"
        "- 1 variante avec lettre en trop ou doublée (ex: DJIMMY, CLAUDEE).\n"
        "RÈGLE STRICTE : Chaque nom doit rester lisible et reconnaissable au premier coup d'œil.\n"
        "Renvoie STRICTEMENT un JSON valide au format exact suivant sans fioritures ni markdown superflu :\n"
        "{\n"
        '  "ID_DISCORD": ["VAR1", "VAR2", "VAR3", "VAR4", "VAR5", "VAR6","VAR7","VAR8","VAR9","VAR10"]\n'
        "}\n\n"
        "LISTE DES CANDIDATS (ID: Nom) :\n" + "\n".join(liste_noms)
    )

    resultat = {}
    try:
        response = await asyncio.to_thread(
            gemini_client.models.generate_content,
            model=MODEL_NAME,
            contents=prompt,
            config={"temperature": 0.9}
        )
        texte = response.text.strip()
        if texte.startswith("```"):
            texte = texte.split("```")[1]
            if texte.startswith("json"):
                texte = texte[4:]
        data = json.loads(texte.strip())
        for k, v in data.items():
            variantes = [str(nom).strip().upper() for nom in v if nom]
            random.shuffle(variantes)
            resultat[int(k)] = variantes
    except Exception as e:
        print(f"⚠️ Erreur pré-génération variantes IA: {e}")

    for m in membres:
        if m.id not in resultat or len(resultat[m.id]) < 3:
            base = m.display_name.upper()
            secours = [
                base,
                base + "E",
                base.replace("C", "K") if "C" in base else base + "H",
                base.replace("I", "Y") if "I" in base else base.replace("Y", "I"),
                base[:-1] if len(base) > 4 else base + "S",
                base
            ]
            random.shuffle(secours)
            resultat[m.id] = secours

    return resultat


def creer_image_parchemin_depuis_jpeg(nom_affiche: str) -> io.BytesIO:
    """Ouvre parchemin_vierge.jpeg et écrit le nom au centre façon charbon de bois."""
    if os.path.exists(CHEMIN_PARCHEMIN_JPEG):
        img = Image.open(CHEMIN_PARCHEMIN_JPEG).convert("RGBA")
    else:
        img = Image.new("RGBA", (800, 800), (228, 205, 160, 255))

    largeur, hauteur = img.size
    draw = ImageDraw.Draw(img)

    taille_police = max(32, int(hauteur * 0.08))
    police = charger_police(taille=taille_police)

    texte = nom_affiche.upper()
    bbox = draw.textbbox((0, 0), texte, font=police)
    w_txt = bbox[2] - bbox[0]
    h_txt = bbox[3] - bbox[1]

    pos_x = (largeur - w_txt) // 2
    pos_y = int(hauteur * 0.45) - (h_txt // 2)

    draw.text((pos_x + 3, pos_y + 3), texte, fill=(60, 35, 15, 120), font=police)
    draw.text((pos_x, pos_y), texte, fill=(25, 15, 5, 245), font=police)

    tampon = io.BytesIO()
    img.save(tampon, format="PNG")
    tampon.seek(0)
    return tampon


async def recuperer_photo_candidat(guild: discord.Guild, membre: discord.Member) -> bytes:
    """Récupère l'image postée dans le salon des présentations, sinon l'avatar Discord."""
    channel_pres = guild.get_channel(CHAN_PRESENTATION_ID)
    if channel_pres:
        try:
            async for msg in channel_pres.history(limit=120):
                est_concerne = (
                    membre in msg.mentions 
                    or membre.display_name.lower() in msg.content.lower()
                    or any(membre.display_name.lower() in (e.description or "").lower() for e in msg.embeds)
                    or any(membre.display_name.lower() in (e.title or "").lower() for e in msg.embeds)
                )

                if est_concerne:
                    for att in msg.attachments:
                        if att.content_type and att.content_type.startswith("image/"):
                            return await att.read()
                    for emb in msg.embeds:
                        url_cible = (emb.image.url if emb.image else None) or (emb.thumbnail.url if emb.thumbnail else None)
                        if url_cible:
                            async with aiohttp.ClientSession() as session:
                                async with session.get(url_cible) as resp:
                                    if resp.status == 200:
                                        return await resp.read()
        except Exception as e:
            print(f"⚠️ Erreur récupération photo présentation: {e}")

    return await membre.display_avatar.read()


def generer_image_candidat_en_flammes_depuis_jpeg(photo_bytes: bytes) -> io.BytesIO:
    """Incruste la photo SOUS le cadre de feu avec masque d'adoucissement et ambiance braise."""
    if os.path.exists(CHEMIN_BRASIER_JPEG):
        fond_flammes = Image.open(CHEMIN_BRASIER_JPEG).convert("RGBA")
    else:
        fond_flammes = Image.new("RGBA", (1024, 1024), (20, 5, 5, 255))

    largeur, hauteur = fond_flammes.size

    cadre_w = int(largeur * 0.54)
    cadre_h = int(hauteur * 0.50)
    pos_x = (largeur - cadre_w) // 2
    pos_y = int(hauteur * 0.17)

    try:
        portrait_src = Image.open(io.BytesIO(photo_bytes)).convert("RGBA")
        portrait = ImageOps.fit(portrait_src, (cadre_w, cadre_h), centering=(0.5, 0.4))

        # Masque avec fondu progressif sur les bords
        masque = Image.new("L", (cadre_w, cadre_h), 0)
        draw_m = ImageDraw.Draw(masque)
        marge = 25
        draw_m.rectangle([marge, marge, cadre_w - marge, cadre_h - marge], fill=255)
        masque = masque.filter(ImageFilter.GaussianBlur(radius=18))

        portrait_fondu = Image.new("RGBA", (cadre_w, cadre_h), (0, 0, 0, 0))
        portrait_fondu.paste(portrait, (0, 0), masque)

        # Filtres d'intégration d'éclairage : chaleur orange + assombrissement supérieur
        filtre_chaud = Image.new("RGBA", (cadre_w, cadre_h), (255, 90, 0, 75))
        filtre_nuit = Image.new("RGBA", (cadre_w, cadre_h), (0, 0, 0, 0))
        draw_fn = ImageDraw.Draw(filtre_nuit)
        for y in range(int(cadre_h * 0.35)):
            alpha = int(140 * (1 - (y / (cadre_h * 0.35))))
            draw_fn.line([(0, y), (cadre_w, y)], fill=(10, 5, 0, alpha))

        portrait_fondu = Image.alpha_composite(portrait_fondu, filtre_chaud)
        portrait_fondu = Image.alpha_composite(portrait_fondu, filtre_nuit)

        # Composition : le portrait est posé puis les flammes lumineuses passent devant
        scene = Image.new("RGBA", (largeur, hauteur), (12, 6, 4, 255))
        scene.paste(portrait_fondu, (pos_x, pos_y), portrait_fondu)

        masque_flammes = fond_flammes.convert("L").point(lambda p: 255 if p > 35 else int(p * 2.5))
        masque_flammes = masque_flammes.filter(ImageFilter.GaussianBlur(radius=2))
        scene.paste(fond_flammes, (0, 0), masque_flammes)

        zone_bas = (0, int(hauteur * 0.75), largeur, hauteur)
        scene.paste(fond_flammes.crop(zone_bas), zone_bas)

        tampon = io.BytesIO()
        scene.save(tampon, format="PNG")
        tampon.seek(0)
        return tampon

    except Exception as e:
        print(f"⚠️ Erreur composition photo : {e}")
        tampon = io.BytesIO()
        fond_flammes.save(tampon, format="PNG")
        tampon.seek(0)
        return tampon


async def terminer_et_bruler(channel: discord.TextChannel, elimine: discord.Member):
    """Envoie l'image fondue dans le brasier et clôture le conseil."""
    photo_bytes = await recuperer_photo_candidat(channel.guild, elimine)
    img_flammes = await asyncio.to_thread(generer_image_candidat_en_flammes_depuis_jpeg, photo_bytes)
    fichier = discord.File(img_flammes, filename="sentence.png")

    embed = discord.Embed(
        title="🔥 LA SENTENCE EST IRRÉVOCABLE",
        description=(
            f"# {elimine.display_name.upper()}, LES AVENTURIERS ONT DÉCIDÉ DE VOUS ÉLIMINER.\n\n"
            f"*{elimine.mention}, prenez votre sac à dos, venez me rejoindre avec votre flambeau.*\n\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "💨 *(Denis souffle sur le flambeau)*\n"
            f"**« {elimine.display_name}, votre flambeau est éteint. Votre aventure s'arrête ce soir. »**\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
        ),
        color=discord.Color.dark_red()
    )
    embed.set_image(url="attachment://sentence.png")
    embed.set_footer(text="Koh-Lanta • Conseil d'Immunité")

    await channel.send(content=f"💀 {elimine.mention}", file=fichier, embed=embed)


# --------------------------------------------------------
# 2. COMMANDES SLASH DU CONSEIL
# --------------------------------------------------------

@bot.tree.command(
    name="demarrer_conseil",
    description="Initialise le conseil, lit l'équipe et prépare les noms pour un dépouillement instantané."
)
@app_commands.describe(
    equipe="Rôle de la tribu convoquée au conseil",
    total_votants="Nombre total de bulletins dans l'urne"
)
@app_commands.check(est_orga_ou_admin)
async def demarrer_conseil(interaction: discord.Interaction, equipe: discord.Role, total_votants: int):
    if total_votants < 2:
        await interaction.response.send_message("❌ Il faut au moins 2 votants.", ephemeral=True)
        return

    await interaction.response.defer()

    membres = [m for m in equipe.members if not m.bot]
    if not membres:
        await interaction.followup.send(f"❌ Aucun membre trouvé sous le rôle {equipe.mention}.", ephemeral=True)
        return

    banque_noms = await pregenerer_variantes_equipe_ia(membres)

    seuil_majorite = (total_votants // 2) + 1
    SESSIONS_CONSEIL[interaction.channel_id] = {
        "equipe": equipe,
        "total_votants": total_votants,
        "seuil_majorite": seuil_majorite,
        "decompte": Counter(),
        "votes_depouilles": 0,
        "banque_variantes": banque_noms,
        "termine": False
    }

    embed = discord.Embed(
        title="🔥 LE CONSEIL D'IMMUNITÉ EST OUVERT",
        description=(
            f"Tribu convoquée : {equipe.mention} (**{len(membres)} aventuriers**)\n"
            f"📥 **{total_votants} bulletins** dans l'urne.\n"
            f"⚖️ Seuil d'élimination : **{seuil_majorite} voix**.\n\n"
            "✨ *Tous les bulletins ont été préparés dans l'urne.*\n\n"
            "*« Si quelqu'un possède un collier d'immunité et souhaite le jouer, c'est le moment de me le remettre. »*"
        ),
        color=discord.Color.dark_orange()
    )
    embed.set_footer(text="Enchaîne les bulletins avec /depouiller_vote")
    await interaction.followup.send(embed=embed)


@bot.tree.command(
    name="depouiller_vote",
    description="Sors et affiche immédiatement le prochain bulletin de l'urne."
)
@app_commands.describe(candidat="La personne dont le nom est sur ce bulletin")
@app_commands.check(est_orga_ou_admin)
async def depouiller_vote(interaction: discord.Interaction, candidat: discord.Member):
    cid = interaction.channel_id
    if cid not in SESSIONS_CONSEIL:
        await interaction.response.send_message("❌ Aucun conseil en cours ici. Lance d'abord `/demarrer_conseil`.", ephemeral=True)
        return

    session = SESSIONS_CONSEIL[cid]
    if session["termine"]:
        await interaction.response.send_message("⚠️ Ce conseil est déjà terminé.", ephemeral=True)
        return

    if session.get("type") == "assurance":
        await interaction.response.send_message(
            "⚠️ Ce conseil est sous Assurance Survie. Utilise `/devoiler_vote_assurance`.", ephemeral=True)
        return

    await interaction.response.defer()

    # Conseil avec collier d'immunité : logique dédiée
    if session.get("type") == "collier":
        await _depouiller_collier(interaction, session, candidat, cid)
        return

    session["votes_depouilles"] += 1
    index = session["votes_depouilles"]
    session["decompte"][candidat.id] += 1
    voix_actuelles = session["decompte"][candidat.id]

    pool = session["banque_variantes"].get(candidat.id, [])
    if not pool:
        pool = [candidat.display_name.upper(), candidat.display_name.upper() + "E"]
        session["banque_variantes"][candidat.id] = pool

    nom_choisi = pool.pop(0)
    pool.append(nom_choisi)

    img_buf = await asyncio.to_thread(creer_image_parchemin_depuis_jpeg, nom_choisi)
    fichier = discord.File(img_buf, filename="bulletin.png")

    lignes = [
        f"▫️ **{(interaction.guild.get_member(uid) or candidat).display_name}** : {cnt} vote{'s' if cnt > 1 else ''}"
        for uid, cnt in session["decompte"].most_common()
    ]

    embed_vote = discord.Embed(
        title=f"📜 BULLETIN #{index} SUR {session['total_votants']}",
        description=(
            f"Le nom inscrit est : **{nom_choisi}** *(pour {candidat.mention})*.\n\n"
            f"📊 **État de l'urne :**\n" + "\n".join(lignes)
        ),
        color=discord.Color.from_rgb(212, 175, 55)
    )
    embed_vote.set_image(url="attachment://bulletin.png")
    await interaction.followup.send(file=fichier, embed=embed_vote)

    # Majorité absolue atteinte
    if voix_actuelles >= session["seuil_majorite"]:
        session["termine"] = True
        votes_restants = session["total_votants"] - session["votes_depouilles"]
        txt_victoire = f"🛑 **{candidat.mention} a recueilli la majorité absolue ({voix_actuelles} voix).**"
        if votes_restants > 0:
            txt_victoire += (
                f"\n\nInutile de dépouiller les **{votes_restants} bulletin{'s' if votes_restants > 1 else ''}** restant{'s' if votes_restants > 1 else ''} : "
                f"**ils sont tous contre {candidat.mention}**."
            )

        embed_fin = discord.Embed(
            title="🛑 LA SENTENCE EST INÉVITABLE",
            description=txt_victoire,
            color=discord.Color.red()
        )
        await interaction.channel.send(embed=embed_fin)
        await asyncio.sleep(2)
        await terminer_et_bruler(interaction.channel, candidat)
        del SESSIONS_CONSEIL[cid]
        return

    # Alerte vote décisif
    votes_restants = session["total_votants"] - session["votes_depouilles"]
    if votes_restants > 0:
        candidats_danger = [
            interaction.guild.get_member(uid)
            for uid, c in session["decompte"].items()
            if c == session["seuil_majorite"] - 1
        ]
        if candidats_danger:
            mentions = ", ".join([m.mention for m in candidats_danger if m])
            embed_suspense = discord.Embed(
                title="⚡ SUSPENSE : LE PROCHAIN VOTE PEUT ÊTRE DÉCISIF !",
                description=f"Si le nom de {mentions} ressort au prochain bulletin, son élimination sera définitive !",
                color=discord.Color.gold()
            )
            await interaction.channel.send(embed=embed_suspense)

    # Fin de dépouillement standard
    if session["votes_depouilles"] >= session["total_votants"]:
        session["termine"] = True
        top_uid, _ = session["decompte"].most_common(1)[0]
        elimine = interaction.guild.get_member(top_uid) or candidat
        await terminer_et_bruler(interaction.channel, elimine)
        del SESSIONS_CONSEIL[cid]

# ==============================================================================
# CONSEIL ASSURANCE SURVIE
# ==============================================================================

@bot.tree.command(
    name="demarrer_conseil_assurance",
    description="Initialise un conseil avec un joueur ayant joué une Assurance Survie."
)
@app_commands.describe(
    equipe="Rôle de la tribu convoquée au conseil",
    total_votants="Nombre total de bulletins dans l'urne",
    joueur_assure="Le joueur qui a joué son assurance survie"
)
@app_commands.check(est_orga_ou_admin)
async def demarrer_conseil_assurance(
    interaction: discord.Interaction, 
    equipe: discord.Role, 
    total_votants: int,
    joueur_assure: discord.Member
):
    if total_votants < 2:
        await interaction.response.send_message("❌ Il faut au moins 2 votants.", ephemeral=True)
        return

    await interaction.response.defer()

    membres = [m for m in equipe.members if not m.bot]
    if not membres:
        await interaction.followup.send(f"❌ Aucun membre trouvé sous le rôle {equipe.mention}.", ephemeral=True)
        return

    banque_noms = await pregenerer_variantes_equipe_ia(membres)

    SESSIONS_CONSEIL[interaction.channel_id] = {
        "equipe": equipe,
        "total_votants": total_votants,
        "decompte": Counter(),
        "votes_depouilles": 0,
        "banque_variantes": banque_noms,
        "joueur_assure": joueur_assure,
        "type": "assurance",
        "termine": False
    }

    embed = discord.Embed(
        title="🛡️ CONSEIL D'IMMUNITÉ - ASSURANCE SURVIE JOUÉE",
        description=(
            f"Tribu convoquée : {equipe.mention} (**{len(membres)} aventuriers**)\n"
            f"📥 **{total_votants} bulletins** dans l'urne.\n"
            f"🛡️ **Assurance Survie activée** par {joueur_assure.mention} !\n\n"
            "✨ *Tous les bulletins doivent être dépouillés pour déterminer la sentence.*\n\n"
            "*« L'assurance protège celui qui la joue uniquement s'il réunit le plus grand nombre de suffrages. »*"
        ),
        color=discord.Color.blue()
    )
    embed.set_footer(text="Enchaîne les bulletins avec /devoiler_vote_assurance")
    await interaction.followup.send(embed=embed)


@bot.tree.command(
    name="devoiler_vote_assurance",
    description="Sors et affiche le prochain bulletin pour un conseil sous assurance."
)
@app_commands.describe(candidat="La personne dont le nom est sur ce bulletin")
@app_commands.check(est_orga_ou_admin)
async def devoiler_vote_assurance(interaction: discord.Interaction, candidat: discord.Member):
    cid = interaction.channel_id
    if cid not in SESSIONS_CONSEIL:
        await interaction.response.send_message("❌ Aucun conseil en cours ici.", ephemeral=True)
        return

    session = SESSIONS_CONSEIL[cid]
    if session.get("type") != "assurance":
        await interaction.response.send_message("⚠️ Ce conseil n'est pas un conseil Assurance Survie. Utilise `/depouiller_vote`.", ephemeral=True)
        return

    if session["termine"]:
        await interaction.response.send_message("⚠️ Ce conseil est déjà terminé.", ephemeral=True)
        return

    await interaction.response.defer()

    session["votes_depouilles"] += 1
    index = session["votes_depouilles"]
    session["decompte"][candidat.id] += 1

    pool = session["banque_variantes"].get(candidat.id, [])
    if not pool:
        pool = [candidat.display_name.upper(), candidat.display_name.upper() + "E"]
        session["banque_variantes"][candidat.id] = pool

    nom_choisi = pool.pop(0)
    pool.append(nom_choisi)

    img_buf = await asyncio.to_thread(creer_image_parchemin_depuis_jpeg, nom_choisi)
    fichier = discord.File(img_buf, filename="bulletin.png")

    lignes = [
        f"▫️ **{(interaction.guild.get_member(uid) or candidat).display_name}** : {cnt} vote{'s' if cnt > 1 else ''}"
        for uid, cnt in session["decompte"].most_common()
    ]

    embed_vote = discord.Embed(
        title=f"📜 BULLETIN #{index} SUR {session['total_votants']} (ASSURANCE)",
        description=(
            f"Le nom inscrit est : **{nom_choisi}** *(pour {candidat.mention})*.\n\n"
            f"📊 **État de l'urne :**\n" + "\n".join(lignes)
        ),
        color=discord.Color.from_rgb(212, 175, 55)
    )
    embed_vote.set_image(url="attachment://bulletin.png")
    await interaction.followup.send(file=fichier, embed=embed_vote)

    # Fin du dépouillement : Résolution de l'assurance
    if session["votes_depouilles"] >= session["total_votants"]:
        session["termine"] = True
        classement = session["decompte"].most_common()
        joueur_assure = session["joueur_assure"]

        if not classement:
            await interaction.channel.send("❌ Aucun vote enregistre.")
            del SESSIONS_CONSEIL[cid]
            return

        top_score = classement[0][1]
        presents_en_tete = [uid for uid, score in classement if score == top_score]

        # Égalité pour la 1ère place
        if len(presents_en_tete) > 1:
            mentions_egalite = ", ".join([f"<@{uid}>" for uid in presents_en_tete])
            embed_egalite = discord.Embed(
                title="⚖️ ÉGALITÉ AU SOMMET !",
                description=(
                    f"Il y a une égalité à la première place entre {mentions_egalite} avec **{top_score} votes**.\n\n"
                    "L'assurance ne peut pas trancher seule. **Un revote ou une égalité doit être tranché(e) !**"
                ),
                color=discord.Color.gold()
            )
            await interaction.channel.send(embed=embed_egalite)
            del SESSIONS_CONSEIL[cid]
            return

        # Vainqueur absolu des suffrages
        premier_uid = classement[0][0]

        if premier_uid == joueur_assure.id:
            # L'assurance est validée !
            if len(classement) < 2:
                # Tous les votes étaient contre l'assuré uniquement
                embed_seul = discord.Embed(
                    title="🛡️ ASSURANCE ACTIVÉE ! MAIS...",
                    description=f"{joueur_assure.mention} a reçu la totalité des votes et est **immunisé(e)** ! Aucun second candidat à éliminer.",
                    color=discord.Color.green()
                )
                await interaction.channel.send(embed=embed_seul)
            else:
                second_uid = classement[1][0]
                second_score = classement[1][1]
                
                # Vérification s'il y a égalité pour la 2ème place
                presents_deuxieme = [uid for uid, score in classement if score == second_score and uid != premier_uid]
                
                if len(presents_deuxieme) > 1:
                    mentions_2nd = ", ".join([f"<@{uid}>" for uid in presents_deuxieme])
                    embed_eg2 = discord.Embed(
                        title="🛡️ ASSURANCE ACTIVÉE - ÉGALITÉ EN 2ÈME PLACE",
                        description=(
                            f"🛡️ {joueur_assure.mention} arrive 1er ({top_score} votes) et est **IMMUNISÉ(E)** grâce à son assurance !\n\n"
                            f"⚠️ En revanche, il y a une égalité pour la 2ème place entre {mentions_2nd} ({second_score} votes).\n"
                            "**Un revote est nécessaire pour départager les 2èmes.**"
                        ),
                        color=discord.Color.orange()
                    )
                    await interaction.channel.send(embed=embed_eg2)
                else:
                    elimine = interaction.guild.get_member(second_uid) or candidat
                    embed_sauve = discord.Embed(
                        title="🛡️ L'ASSURANCE SURVIE A PARLÉ !",
                        description=(
                            f"🛡️ {joueur_assure.mention} termine 1er avec **{top_score} votes** et est **IMMUNISÉ(E)** !\n\n"
                            f"☠️ C'est donc le 2ème du conseil, **{elimine.mention}** ({second_score} votes), qui est éliminé(e) !"
                        ),
                        color=discord.Color.dark_purple()
                    )
                    await interaction.channel.send(embed=embed_sauve)
                    await asyncio.sleep(2)
                    await terminer_et_bruler(interaction.channel, elimine)
        else:
            # L'assuré n'est pas arrivé seul 1er : l'assurance ne le sauve pas
            elimine = interaction.guild.get_member(premier_uid) or candidat
            embed_echec = discord.Embed(
                title="❌ ASSURANCE INUTILE...",
                description=(
                    f"🛡️ {joueur_assure.mention} n'est pas arrivé(e) en tête du conseil.\n\n"
                    f"☠️️ **{elimine.mention}** termine 1er avec **{top_score} votes** et est éliminé(e) !"
                ),
                color=discord.Color.red()
            )
            await interaction.channel.send(embed=embed_echec)
            await asyncio.sleep(2)
            await terminer_et_bruler(interaction.channel, elimine)

        del SESSIONS_CONSEIL[cid]
        
# ==============================================================================
# CONSEIL COLLIER D'IMMUNITÉ (votes contre l'immunisé annulés)
# ==============================================================================

@bot.tree.command(
    name="demarrer_conseil_collier",
    description="Initialise un conseil où un joueur a joué un collier d'immunité (votes contre lui annulés)."
)
@app_commands.describe(
    equipe="Rôle de la tribu convoquée au conseil",
    total_votants="Nombre total de bulletins dans l'urne",
    joueur_immunise="Le joueur qui a joué son collier d'immunité"
)
@app_commands.check(est_orga_ou_admin)
async def demarrer_conseil_collier(
    interaction: discord.Interaction,
    equipe: discord.Role,
    total_votants: int,
    joueur_immunise: discord.Member
):
    if total_votants < 2:
        await interaction.response.send_message("❌ Il faut au moins 2 votants.", ephemeral=True)
        return

    await interaction.response.defer()

    membres = [m for m in equipe.members if not m.bot]
    if not membres:
        await interaction.followup.send(f"❌ Aucun membre trouvé sous le rôle {equipe.mention}.", ephemeral=True)
        return

    banque_noms = await pregenerer_variantes_equipe_ia(membres)

    SESSIONS_CONSEIL[interaction.channel_id] = {
        "equipe": equipe,
        "total_votants": total_votants,
        "decompte": Counter(),
        "votes_depouilles": 0,
        "votes_annules": 0,
        "banque_variantes": banque_noms,
        "immunise": joueur_immunise,
        "type": "collier",
        "termine": False
    }

    embed = discord.Embed(
        title="📿 CONSEIL D'IMMUNITÉ — COLLIER JOUÉ",
        description=(
            f"Tribu convoquée : {equipe.mention} (**{len(membres)} aventuriers**)\n"
            f"📥 **{total_votants} bulletins** dans l'urne.\n"
            f"📿 **Collier d'immunité joué par** {joueur_immunise.mention} !\n\n"
            "*« Les votes contre lui ne seront pas comptabilisés. »*"
        ),
        color=discord.Color.dark_gold()
    )
    embed.set_footer(text="Enchaîne les bulletins avec /depouiller_vote")
    await interaction.followup.send(embed=embed)


async def _depouiller_collier(interaction: discord.Interaction, session: dict, candidat: discord.Member, cid: int):
    guild = interaction.guild
    immunise = session["immunise"]

    session["votes_depouilles"] += 1
    index = session["votes_depouilles"]
    annule = (candidat.id == immunise.id)

    if annule:
        session["votes_annules"] += 1
    else:
        session["decompte"][candidat.id] += 1

    pool = session["banque_variantes"].get(candidat.id, [])
    if not pool:
        pool = [candidat.display_name.upper(), candidat.display_name.upper() + "E"]
        session["banque_variantes"][candidat.id] = pool
    nom_choisi = pool.pop(0)
    pool.append(nom_choisi)

    img_buf = await asyncio.to_thread(creer_image_parchemin_depuis_jpeg, nom_choisi)
    fichier = discord.File(img_buf, filename="bulletin.png")

    lignes = [
        f"▫️ **{(guild.get_member(uid) or candidat).display_name}** : {cnt} vote{'s' if cnt > 1 else ''}"
        for uid, cnt in session["decompte"].most_common()
    ]
    if session["votes_annules"]:
        lignes.append(f"🚫 **{immunise.display_name}** (collier) : {session['votes_annules']} vote(s) annulé(s)")

    if annule:
        texte_bulletin = (
            f"Le nom inscrit est : **{nom_choisi}** *(pour {candidat.mention})*.\n\n"
            f"📿 **VOTE ANNULÉ !** {immunise.mention} a joué le collier d'immunité : ce bulletin ne compte pas.\n\n"
        )
        couleur = discord.Color.dark_grey()
    else:
        texte_bulletin = f"Le nom inscrit est : **{nom_choisi}** *(pour {candidat.mention})*.\n\n"
        couleur = discord.Color.from_rgb(212, 175, 55)

    embed_vote = discord.Embed(
        title=f"📜 BULLETIN #{index} SUR {session['total_votants']}" + (" — 📿 ANNULÉ" if annule else ""),
        description=texte_bulletin + "📊 **État de l'urne :**\n" + "\n".join(lignes),
        color=couleur
    )
    embed_vote.set_image(url="attachment://bulletin.png")
    await interaction.followup.send(file=fichier, embed=embed_vote)

    restants = session["total_votants"] - session["votes_depouilles"]
    classement = session["decompte"].most_common()
    top_uid, top_score = classement[0] if classement else (None, 0)
    second_score = classement[1][1] if len(classement) > 1 else 0

    # Leader inrattrapable : on arrête le dépouillement
    if top_uid is not None and top_score > second_score + restants:
        session["termine"] = True
        elimine = guild.get_member(top_uid) or candidat
        txt = f"🛑 **{elimine.mention}** est éliminé avec **{top_score} voix valides**."
        if restants > 0:
            txt += f"\n\nInutile de dépouiller les **{restants} bulletin(s)** restant(s) : le résultat ne peut plus changer."
        if session["votes_annules"]:
            txt += f"\n\n📿 {session['votes_annules']} vote(s) contre {immunise.mention} ont été annulés."
        await interaction.channel.send(embed=discord.Embed(
            title="🛑 LA SENTENCE EST INÉVITABLE", description=txt, color=discord.Color.red()))
        await asyncio.sleep(2)
        await terminer_et_bruler(interaction.channel, elimine)
        del SESSIONS_CONSEIL[cid]
        return

    # Fin du dépouillement sans vainqueur net
    if restants == 0:
        session["termine"] = True
        if not classement:
            await interaction.channel.send(
                f"📿 **Tous les votes étaient contre {immunise.mention}** : ils sont tous annulés. "
                "Aucun vote valide, une décision des orgas est nécessaire (revote ?)."
            )
        else:
            egalite = [uid for uid, sc in classement if sc == top_score]
            mentions = ", ".join(f"<@{uid}>" for uid in egalite)
            await interaction.channel.send(embed=discord.Embed(
                title="⚖️ ÉGALITÉ !",
                description=f"Égalité entre {mentions} avec **{top_score} voix valides**.\nUn départage (ou revote) est nécessaire.",
                color=discord.Color.gold()
            ))
        del SESSIONS_CONSEIL[cid]


@bot.tree.command(
    name="annuler_conseil",
    description="Annule et réinitialise la séance de dépouillement en cours."
)
@app_commands.check(est_orga_ou_admin)
async def annuler_conseil(interaction: discord.Interaction):
    if interaction.channel_id in SESSIONS_CONSEIL:
        del SESSIONS_CONSEIL[interaction.channel_id]
        await interaction.response.send_message("🗑️ Le conseil a été annulé et réinitialisé.", ephemeral=True)
    else:
        await interaction.response.send_message("Aucun conseil en cours à annuler.", ephemeral=True)

# ========================================================
# MODULE : ÉPREUVE DE RAPIDITÉ DES FLÈCHES & TIR
# ========================================================

CHAN_LOGS_ORGA_ID = 1553032799995564204            # Salon privé des logs orgas
CHAN_BANQUE_QUESTIONS_ID = 1553034639604715581     # Salon des questions (Question | Réponse)
CHAN_BANQUE_FLECHES_ID = 1553050178146275480       # Salon secret des flèches (@Candidat | 1, 4, 7)

BANQUE_QUESTIONS_DYNAMIQUE = []
ETAT_FLECHES = {}  # { user_id: { "membre": Member, "fleches": set(int) } }

SESSION_JEU = {
    "index_liste": 0,
    "duree_sec": 10,
    "actif": False,
    "channel_id": None,
    "num_question": 0,
    "texte_question": "",
    "reponse_cible_brute": "",
    "reponse_cible_num": None,
    "top_depart": 0.0,
    "task_timer": None,
    "reponses_question": {},
    "tireur_autorise_id": None
}


def est_role_orga(user: discord.Member) -> bool:
    """Vérifie si l'utilisateur est admin ou possède un rôle d'organisation."""
    if not isinstance(user, discord.Member):
        return False
    if user.guild_permissions.administrator:
        return True
    roles_orga = {"orga", "organisateur", "admin", "mj", "maitre du jeu", "animation"}
    return any(r.name.lower() in roles_orga for r in user.roles)


def extraire_nombre(texte: str):
    """Extrait le premier entier ou flottant d'une chaîne."""
    texte_propre = texte.replace(",", ".").replace(" ", "")
    match = re.search(r"[-+]?\d*\.?\d+", texte_propre)
    if match:
        try:
            return float(match.group())
        except ValueError:
            return None
    return None


async def charger_questions(guild: discord.Guild) -> int:
    """Scanne le salon des questions ligne par ligne."""
    global BANQUE_QUESTIONS_DYNAMIQUE
    salon = guild.get_channel(CHAN_BANQUE_QUESTIONS_ID)
    if not salon:
        return 0

    nouvelle_banque = []
    async for msg in salon.history(limit=150, oldest_first=True):
        for ligne in msg.content.splitlines():
            ligne = ligne.strip()
            if not ligne or ligne.startswith("#"):
                continue
            if "|" in ligne:
                q, r = ligne.split("|", 1)
                q_clean, r_clean = q.strip(), r.strip()
                if q_clean and r_clean:
                    nouvelle_banque.append((q_clean, r_clean))

    BANQUE_QUESTIONS_DYNAMIQUE = nouvelle_banque
    return len(BANQUE_QUESTIONS_DYNAMIQUE)


async def charger_fleches(guild: discord.Guild) -> int:
    """Scanne le salon secret pour associer les numéros de flèches aux joueurs."""
    global ETAT_FLECHES
    salon = guild.get_channel(CHAN_BANQUE_FLECHES_ID)
    if not salon:
        return 0

    ETAT_FLECHES.clear()
    total = 0
    async for msg in salon.history(limit=100, oldest_first=True):
        for ligne in msg.content.splitlines():
            ligne = ligne.strip()
            if not ligne or ligne.startswith("#") or "|" not in ligne:
                continue

            cible_str, fleches_str = ligne.split("|", 1)
            cible_str = cible_str.strip()

            membre = None
            if msg.mentions:
                for m in msg.mentions:
                    if m.mention in cible_str or str(m.id) in cible_str:
                        membre = m
                        break
            if not membre:
                nom_cible = cible_str.replace("@", "").strip().lower()
                for m in guild.members:
                    if m.display_name.lower() == nom_cible or m.name.lower() == nom_cible:
                        membre = m
                        break

            if membre:
                nums = [int(n) for n in re.findall(r"\d+", fleches_str)]
                if nums:
                    ETAT_FLECHES[membre.id] = {
                        "membre": membre,
                        "fleches": set(nums)
                    }
                    total += 1
    return total


async def configurer_et_charger_epreuve(guild: discord.Guild, duree_sec: int = 10, depart_question: int = 1):
    nb_q = await charger_questions(guild)
    nb_f = await charger_fleches(guild)

    SESSION_JEU["duree_sec"] = max(3, duree_sec)
    idx_depart = max(0, depart_question - 1)
    if idx_depart >= nb_q and nb_q > 0:
        idx_depart = 0

    SESSION_JEU["index_liste"] = idx_depart
    SESSION_JEU["num_question"] = idx_depart
    return nb_q, nb_f, SESSION_JEU["duree_sec"], idx_depart + 1


async def timer_question(channel: discord.TextChannel, num_q: int, duree: int):
    await asyncio.sleep(duree)
    if SESSION_JEU.get("actif") and SESSION_JEU.get("num_question") == num_q:
        await cloturer_question_et_donner_main(channel)


async def lancer_question_moteur(channel: discord.TextChannel, q_texte: str, q_rep: str, auteur: discord.Member):
    if SESSION_JEU.get("task_timer") and not SESSION_JEU["task_timer"].done():
        SESSION_JEU["task_timer"].cancel()

    duree = SESSION_JEU["duree_sec"]
    SESSION_JEU["actif"] = True
    SESSION_JEU["channel_id"] = channel.id
    SESSION_JEU["num_question"] += 1
    SESSION_JEU["texte_question"] = q_texte
    SESSION_JEU["reponse_cible_brute"] = q_rep.strip()
    SESSION_JEU["reponse_cible_num"] = extraire_nombre(q_rep)
    SESSION_JEU["reponses_question"].clear()
    SESSION_JEU["tireur_autorise_id"] = None
    SESSION_JEU["top_depart"] = time.time()

    embed = discord.Embed(
        title=f"🏹 MANCHE #{SESSION_JEU['num_question']} — ⏳ {duree} SECONDES !",
        description=(
            f"# {q_texte}\n\n"
            f"⏱️ **{duree} secondes pour répondre dans ce chat !**\n"
            "🎯 *Le plus proche remporte le droit de briser une flèche !*"
        ),
        color=discord.Color.red()
    )
    embed.set_footer(text=f"Lancée par {auteur.display_name} • Fin dans {duree}s pile !")
    await channel.send(embed=embed)

    SESSION_JEU["task_timer"] = asyncio.create_task(timer_question(channel, SESSION_JEU["num_question"], duree))


async def cloturer_question_et_donner_main(channel: discord.TextChannel):
    if SESSION_JEU.get("task_timer") and not SESSION_JEU["task_timer"].done():
        SESSION_JEU["task_timer"].cancel()

    SESSION_JEU["actif"] = False
    reponses = list(SESSION_JEU["reponses_question"].values())
    cible_num = SESSION_JEU["reponse_cible_num"]
    cible_texte = SESSION_JEU["reponse_cible_brute"].lower()

    if not reponses:
        embed_vide = discord.Embed(
            title=f"⌛ FIN MANCHE #{SESSION_JEU['num_question']}",
            description=f"🎯 **Réponse attendue : `{SESSION_JEU['reponse_cible_brute']}`**\n\n*Aucune réponse reçue à temps. Personne ne tire !*",
            color=discord.Color.dark_grey()
        )
        await channel.send(embed=embed_vide)
        return

    # Tri par précision puis rapidité
    if cible_num is not None:
        for r in reponses:
            val = r["val_num"]
            r["ecart"] = abs(val - cible_num) if val is not None else float("inf")
        reponses.sort(key=lambda x: (0 if x["ecart"] != float("inf") else 1, x["ecart"], x["chrono"]))
    else:
        for r in reponses:
            r["ratio"] = SequenceMatcher(None, cible_texte, r["texte"].lower()).ratio()
            r["ecart"] = round(1.0 - r["ratio"], 3)
        reponses.sort(key=lambda x: (-r["ratio"], x["chrono"]))

    # Attribution du droit exclusif de tir au 1er
    vainqueur_data = reponses[0]
    vainqueur = vainqueur_data["membre"]
    SESSION_JEU["tireur_autorise_id"] = vainqueur.id

    # Construction du classement complet des distances
    lignes_classement = []
    for index, r in enumerate(reponses, 1):
        medaille = "🥇" if index == 1 else ("🥈" if index == 2 else ("🥉" if index == 3 else f"`#{index}`"))
        
        if cible_num is not None:
            if r["ecart"] != float("inf"):
                info_ecart = f"Écart : **{r['ecart']:g}**"
            else:
                info_ecart = "*(Nombre non détecté)*"
        else:
            pct_ressemblance = round(r.get("ratio", 0) * 100, 1)
            info_ecart = f"Précision : **{pct_ressemblance}%**"

        lignes_classement.append(
            f"{medaille} **{r['membre'].display_name}** ➔ `{r['texte']}` ({info_ecart} • `{r['chrono']:.2f}s`)"
        )

    description_resultats = (
        f"**Question :** {SESSION_JEU['texte_question']}\n"
        f"🎯 **Réponse officielle : `{SESSION_JEU['reponse_cible_brute']}`**\n\n"
        f"📊 **CLASSEMENT DE LA MANCHE :**\n"
        + "\n".join(lignes_classement) + "\n\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"🏹 **À TOI DE BRISER UNE FLÈCHE {vainqueur.mention} !**\n"
        f"Tape la commande ci-dessous pour tirer :\n"
        f"👉 `!casser @Joueur <numero>` *(ex: `!casser @Sarah 3`)*"
    )

    embed_resultat = discord.Embed(
        title=f"🎯 {vainqueur.display_name.upper()} EST LE PLUS PROCHE !",
        description=description_resultats,
        color=discord.Color.gold()
    )
    embed_resultat.set_thumbnail(url=vainqueur.display_avatar.url)
    embed_resultat.set_footer(text=f"Seul {vainqueur.display_name} peut utiliser !casser")
    
    await channel.send(content=vainqueur.mention, embed=embed_resultat)

async def action_casser_fleche(channel: discord.TextChannel, tireur: discord.Member, message_content: str, mentions_utilisateurs: list, mentions_roles: list):
    # 1. Vérification du tireur légitime
    if not est_role_orga(tireur) and tireur.id != SESSION_JEU.get("tireur_autorise_id"):
        await channel.send(f"⛔ {tireur.mention}, ce n'est pas ton tour de tirer !", delete_after=5)
        return

    # 2. Résolution de la cible (soit un utilisateur mentionné, soit un rôle mentionné)
    cible = None
    numero_f = None

    # Extraction du numéro dans le message
    parties = message_content.split()
    for p in parties:
        if p.isdigit():
            numero_f = int(p)
            break

    # Cas A : Un utilisateur a été tagué (@Pseudo)
    if mentions_utilisateurs:
        cible = mentions_utilisateurs[0]

    # Cas B : Un rôle a été tagué (@Role) et aucun utilisateur direct
    elif mentions_roles:
        role_cible = mentions_roles[0]
        # On cherche le premier membre du serveur qui a ce rôle et qui est enregistré dans les flèches
        for m in role_cible.members:
            if m.id in ETAT_FLECHES:
                cible = m
                break
        # Si aucun membre enregistré n'a ce rôle, on prend juste le premier membre du rôle par défaut
        if not cible and role_cible.members:
            cible = role_cible.members[0]

    # Validation de la cible et du numéro
    if not cible or numero_f is None:
        await channel.send("⚠️ Syntaxe invalide. Utilise : `!casser @Joueur ou @Role <numero>` *(ex: `!casser @Achille 5`)*", delete_after=6)
        return

    if cible.id not in ETAT_FLECHES:
        await channel.send(f"⚠️ {cible.display_name} n'a pas de flèches enregistrées pour cette épreuve.", delete_after=5)
        return

    # Consomme le droit de tir immédiatement pour éviter les spams
    SESSION_JEU["tireur_autorise_id"] = None
    data_cible = ETAT_FLECHES[cible.id]
    fleches_candidat = data_cible["fleches"]

    # --- SÉQUENCE DE SUSPENSE ---
    embed_suspense = discord.Embed(
        title="🏹 TIR EN COURS...",
        description=(
            f"**{tireur.display_name}** bande son arc et ajuste sa mire...\n"
            f"🎯 Cible désignée : {cible.mention}\n"
            f"🔢 Flèche ciblée : **n°{numero_f}**\n\n"
            "*(La flèche file dans les airs...)* 💨"
        ),
        color=discord.Color.gold()
    )
    msg_suspense = await channel.send(embed=embed_suspense)
    await asyncio.sleep(2.5)

    await msg_suspense.edit(embed=discord.Embed(
        title="🏹 IMPACT IMMINENT...",
        description=(
            f"La flèche s'approche de la cible de {cible.mention}...\n\n"
            "⏳ *Impact dans 3... 2... 1...*"
        ),
        color=discord.Color.orange()
    ))
    await asyncio.sleep(2.0)

    # --- VERDICT DU TIR ---
    if numero_f in fleches_candidat:
        fleches_candidat.remove(numero_f)
        restantes = len(fleches_candidat)

        embed_hit = discord.Embed(
            title="💥 IMPACT ! FLÈCHE BRISÉE !",
            description=(
                f"🏹 **Plein dans le mille !**\n\n"
                f"La flèche **n°{numero_f}** de {cible.mention} est **CASSÉE EN DEUX** !\n\n"
                f"📊 Il lui reste **{restantes} flèche{'s' if restantes > 1 else ''}** en jeu."
            ),
            color=discord.Color.red()
        )
        await msg_suspense.edit(embed=embed_hit)

        # Si le joueur n'a plus aucune flèche -> Mute du rôle dans le salon
        if restantes == 0:
            role_applique = False
            for overwrite_target in channel.overwrites:
                if isinstance(overwrite_target, discord.Role):
                    if overwrite_target in cible.roles and overwrite_target != channel.guild.default_role:
                        if not any(r_nom in overwrite_target.name.lower() for r_nom in ["orga", "admin", "mj", "bot"]):
                            try:
                                perms = channel.overwrites_for(overwrite_target)
                                perms.send_messages = False
                                perms.send_messages_in_threads = False
                                await channel.set_permissions(
                                    overwrite_target,
                                    overwrite=perms,
                                    reason=f"Élimination des flèches : {cible.display_name}"
                                )
                                role_applique = True
                                break
                            except discord.DiscordException as e:
                                print(f"⚠️ Erreur lors du mute sur le rôle {overwrite_target.name} : {e}")

            if not role_applique:
                try:
                    await channel.set_permissions(cible, send_messages=False, send_messages_in_threads=False, reason="Élimination flèches")
                except discord.DiscordException:
                    pass

            embed_mort = discord.Embed(
                title="💀 ÉLIMINATION DÉFINITIVE !",
                description=(
                    f"# {cible.mention} N'A PLUS DE FLÈCHES !\n\n"
                    "Toutes tes armes sont brisées. Ton aventure sur cette épreuve s'arrête net.\n"
                    "🔒 *Tu passes désormais en simple spectateur dans ce salon.*"
                ),
                color=discord.Color.dark_grey()
            )
            embed_mort.set_thumbnail(url=cible.display_avatar.url)
            await channel.send(embed=embed_mort)

    else:
        embed_rate = discord.Embed(
            title="💨 TIR DANS L'EAU...",
            description=(
                f"🏹 La flèche se plante dans le décor à côté !\n\n"
                f"❌ **Raté pour {tireur.display_name} !**\n"
                f"La flèche **n°{numero_f}** n'existe pas ou a déjà été brisée sur {cible.mention}."
            ),
            color=discord.Color.light_grey()
        )
        await msg_suspense.edit(embed=embed_rate)

    await channel.send("➡️ *Prêt pour la suite ? Tapez `!s` pour lancer la question suivante.*")


async def action_question_suivante(channel: discord.TextChannel, auteur: discord.Member):
    global BANQUE_QUESTIONS_DYNAMIQUE
    if not BANQUE_QUESTIONS_DYNAMIQUE:
        nb_q, _, _, _ = await configurer_et_charger_epreuve(channel.guild)
        if nb_q == 0:
            await channel.send("❌ Aucune question trouvée. Vérifie l'ID du salon `CHAN_BANQUE_QUESTIONS_ID`.")
            return

    idx = SESSION_JEU["index_liste"]
    if idx >= len(BANQUE_QUESTIONS_DYNAMIQUE):
        await channel.send("🏁 **Toutes les questions préparées ont été posées !** Tapez `!charger` pour relancer.")
        return

    q_texte, q_rep = BANQUE_QUESTIONS_DYNAMIQUE[idx]
    SESSION_JEU["index_liste"] += 1
    await lancer_question_moteur(channel, q_texte, q_rep, auteur)


# ========================================================
# COMMANDES SLASH ÉPREUVE DES FLÈCHES
# ========================================================

@bot.tree.command(name="charger_epreuve", description="Configure et recharge l'épreuve des flèches.")
@app_commands.describe(
    temps_sec="Temps pour répondre en secondes (défaut : 10)",
    question_depart="Numéro de la question où commencer (défaut : 1)"
)
@app_commands.check(est_orga_ou_admin)
async def charger_epreuve_slash(interaction: discord.Interaction, temps_sec: int = 10, question_depart: int = 1):
    await interaction.response.defer(ephemeral=True)
    nb_q, nb_f, sec, q_deb = await configurer_et_charger_epreuve(interaction.guild, temps_sec, question_depart)
    await interaction.followup.send(
        f"✅ **Épreuve synchronisée !**\n"
        f"📚 Questions : **{nb_q}** (Départ à la **Q#{q_deb}**)\n"
        f"🎯 Candidats configurés : **{nb_f}**\n"
        f"⏱️ Chrono réglé à : **{sec} secondes**",
        ephemeral=True
    )


@bot.tree.command(name="suivante", description="Envoie la question suivante.")
@app_commands.check(est_orga_ou_admin)
async def suivante_slash(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    await action_question_suivante(interaction.channel, interaction.user)
    await interaction.followup.send("Question lancée !", ephemeral=True)


@bot.tree.command(name="cloturer_vitesse", description="Arrête immédiatement la manche active.")
@app_commands.check(est_orga_ou_admin)
async def cloturer_vitesse_slash(interaction: discord.Interaction):
    if not SESSION_JEU.get("actif"):
        await interaction.response.send_message("❌ Aucune manche active.", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True)
    await cloturer_question_et_donner_main(interaction.channel)
    await interaction.followup.send("Manche clôturée !", ephemeral=True)


# ========================================================
# ÉCOUTEUR UNIQUE ON_MESSAGE
# ========================================================

@bot.event
async def on_message(message: discord.Message):
    if message.author.bot:
        return

    contenu = message.content.strip()

    # 1. ÉPREUVE DES FLÈCHES : !casser @Candidat ou @Role <num>
    if contenu.lower().startswith("!casser "):
        await action_casser_fleche(
            channel=message.channel,
            tireur=message.author,
            message_content=contenu,
            mentions_utilisateurs=message.mentions,
            mentions_roles=message.role_mentions
        )
        return

    # 2. COMMANDES ORGAS (!s, !charger, !stop, !reset_q)
    if contenu.startswith("!") and isinstance(message.author, discord.Member) and est_role_orga(message.author):
        cmd_parts = contenu.split()
        cmd = cmd_parts[0].lower()

        if cmd in ["!suivante", "!s", "!next"]:
            try:
                await message.delete()
            except discord.DiscordException:
                pass
            await action_question_suivante(message.channel, message.author)
            return

        if cmd in ["!charger", "!load"]:
            try:
                await message.delete()
            except discord.DiscordException:
                pass
            sec_param = 10
            dep_param = 1
            if len(cmd_parts) >= 2 and cmd_parts[1].isdigit():
                sec_param = int(cmd_parts[1])
            if len(cmd_parts) >= 3 and cmd_parts[2].isdigit():
                dep_param = int(cmd_parts[2])

            nb_q, nb_f, sec, q_deb = await configurer_et_charger_epreuve(message.guild, sec_param, dep_param)
            await message.channel.send(
                f"⚙️ **Épreuve prête :** {nb_q} questions | Départ **Q#{q_deb}** | Chrono **{sec}s** | {nb_f} candidats configurés.",
                delete_after=6
            )
            return

        if cmd in ["!stop", "!fin"]:
            try:
                await message.delete()
            except discord.DiscordException:
                pass
            if SESSION_JEU.get("actif"):
                await cloturer_question_et_donner_main(message.channel)
            return

        if cmd == "!reset_q":
            SESSION_JEU["index_liste"] = 0
            SESSION_JEU["num_question"] = 0
            try:
                await message.delete()
            except discord.DiscordException:
                pass
            await message.channel.send("🔄 *Liste réinitialisée à la Question 1.*", delete_after=3)
            return

    # 3. INTERCEPTION DES RÉPONSES (10S CHRONO - VISIBLES DANS LE CHAT)
    if SESSION_JEU.get("actif") and message.channel.id == SESSION_JEU.get("channel_id"):
        # Les messages restent désormais visibles dans le salon

        chrono = time.time() - SESSION_JEU["top_depart"]
        uid = message.author.id

        if uid not in SESSION_JEU["reponses_question"]:
            val_num = extraire_nombre(contenu)
            SESSION_JEU["reponses_question"][uid] = {
                "membre": message.author,
                "chrono": chrono,
                "texte": contenu,
                "val_num": val_num
            }

            salon_orga = message.guild.get_channel(CHAN_LOGS_ORGA_ID)
            if salon_orga:
                rang = len(SESSION_JEU["reponses_question"])
                embed_log = discord.Embed(
                    title=f"⚡ Q#{SESSION_JEU['num_question']} — #{rang} en `{chrono:.2f}s`",
                    description=f"**{message.author.display_name}** : `{contenu}` (Cible: `{SESSION_JEU['reponse_cible_brute']}`)",
                    color=discord.Color.green(),
                    timestamp=discord.utils.utcnow()
                )
                await salon_orga.send(embed=embed_log)
        return
    # 4. MODULE BROUILLEUR
    if message.channel.id in SALONS_BROUILLEUR_ACTIFS and message.content.strip():
        if not message.content.startswith(("!", "/")):
            try:
                await message.delete()
                texte_brouille = await transformer_en_charabia_ia(message.content.strip())
                webhooks = await message.channel.webhooks()
                webhook = next((w for w in webhooks if w.user.id == bot.user.id), None)
                if webhook:
                    await webhook.send(
                        content=texte_brouille,
                        username=message.author.display_name,
                        avatar_url=message.author.display_avatar.url
                    )
                return
            except Exception as e:
                print(f"Erreur brouilleur : {e}")

    # 5. MODULE DÉCODEUR HUMORISTIQUE
    if message.channel.id in SESSIONS_DECODEUR:
        cible_data = SESSIONS_DECODEUR[message.channel.id]
        if message.author.id == cible_data.get("user_id"):
            texte = message.content.strip()
            if len(texte) >= 2:
                async with message.channel.typing():
                    traduction = await decoder_charabia_ia(message.author.display_name, texte)
                    embed_decodeur = discord.Embed(
                        description=f"🌐 **DÉCODEUR OFFICIEL — Langue parlée : `{message.author.display_name}`**\n\n{traduction}",
                        color=discord.Color.teal()
                    )
                    await message.reply(embed=embed_decodeur, mention_author=False)

    # 7. MODULE DRAFT / COMPOSITION DES ÉQUIPES
    if ETAT_COMPOSITION.get("actif") and message.channel.id == ETAT_COMPOSITION.get("channel_id"):
        cap1 = ETAT_COMPOSITION.get("capitaine_1")
        tour = ETAT_COMPOSITION.get("tour")
        cap_actif = cap1 if tour == 1 else ETAT_COMPOSITION.get("capitaine_2")
        role_actif = ETAT_COMPOSITION.get("role_1") if tour == 1 else ETAT_COMPOSITION.get("role_2")
        cap_suivant = ETAT_COMPOSITION.get("capitaine_2") if tour == 1 else cap1

        if cap_actif and message.author.id == cap_actif.id and message.mentions:
            cible = message.mentions[0]
            r1 = ETAT_COMPOSITION.get("role_1")
            r2 = ETAT_COMPOSITION.get("role_2")

            if not cible.bot and r1 not in cible.roles and r2 not in cible.roles:
                try:
                    await cible.add_roles(role_actif, reason=f"Choisi par {cap_actif.display_name}")
                    ETAT_COMPOSITION["tour"] = 2 if tour == 1 else 1
                    couleur = getattr(role_actif, "color", discord.Color.gold())
                    embed_choix = discord.Embed(
                        title="🤝 NOUVELLE RECRUE !",
                        description=(
                            f"🔴 **{cible.mention}** rejoint l'équipe {role_actif.mention} !\n\n"
                            f"👉 **Au tour de {cap_suivant.mention}** de faire son choix !"
                        ),
                        color=couleur if couleur.value != 0 else discord.Color.gold()
                    )
                    await message.channel.send(embed=embed_choix)
                except discord.DiscordException as e:
                    await message.channel.send(f"❌ Erreur attribution rôle : {e}")

    await bot.process_commands(message)
GRID_WIDTH = 11
GRID_HEIGHT = 11

MOTS_SLAM = {
    1:  {"mot": "BIOCHIMIE", "x": 1, "y": 0,  "dir": "H", "trouve": False},
    2:  {"mot": "BAK",       "x": 1, "y": 0,  "dir": "V", "trouve": False},
    3:  {"mot": "CHIEF",     "x": 4, "y": 0,  "dir": "V", "trouve": False},
    4:  {"mot": "KOZIELLO",  "x": 1, "y": 2,  "dir": "H", "trouve": False},
    5:  {"mot": "SHEFFIELD", "x": 1, "y": 4,  "dir": "H", "trouve": False},
    6:  {"mot": "FIRMIN",    "x": 5, "y": 4,  "dir": "V", "trouve": False},
    7:  {"mot": "SENEGAL",   "x": 1, "y": 4,  "dir": "V", "trouve": False},
    8:  {"mot": "ROMANO",    "x": 5, "y": 6,  "dir": "H", "trouve": False},
    9:  {"mot": "COREEN",    "x": 10, "y": 5, "dir": "V", "trouve": False},
    10: {"mot": "VITESSE",  "x": 4, "y": 8,  "dir": "H", "trouve": False},
    11: {"mot": "LISBONNE", "x": 1, "y": 10, "dir": "H", "trouve": False},
}
# Variable globale de session Slam pour le salon
SESSION_SLAM = {}

def initialiser_session():
    return {
        "mots": {num: data.copy() for num, data in MOTS_SLAM.items()},
        "lettres_relevees": set(),
        "lettre_surbrillance": None,
        "mots_surbrillance": []
    }

# ==============================================================================
# GÉNÉRATION DE L'IMAGE PILLOW
# ==============================================================================

def generer_image_grille_slam(session):
    cell_size = 50
    margin = 40
    img_w = GRID_WIDTH * cell_size + margin * 2
    img_h = GRID_HEIGHT * cell_size + margin * 2

    img = Image.new("RGB", (img_w, img_h), "#FFFFFF")
    draw = ImageDraw.Draw(img)

    try:
        font_letter = ImageFont.truetype("arial.ttf", 26)
        font_num = ImageFont.truetype("arial.ttf", 14)
    except IOError:
        font_letter = ImageFont.load_default()
        font_num = ImageFont.load_default()

    # Couleurs
    COLOR_BG_CASE = "#FFFFFF"
    COLOR_BG_REVEALED = "#F0F0F0"
    COLOR_BG_HIGHLIGHT = "#FFF176"  # Jaune lumineux pour les mots en surbrillance
    COLOR_BORDER = "#000000"
    COLOR_TEXT = "#000000"
    COLOR_NUM_H = "#FF8C00"  # Orange pour les horizontaux
    COLOR_NUM_V = "#1E88E5"  # Bleu pour les verticaux

    # 1. Identifier toutes les cases qui font partie du puzzle
    cases = {}  # (x, y) -> {"lettre": L, "visibles": [bool], "highlight": bool}
    
    for num, info in session["mots"].items():
        m_x, m_y = info["x"], info["y"]
        mot = info["mot"]
        est_trouve = info["trouve"]
        est_en_surbrillance = num in session["mots_surbrillance"]

        for i, char in enumerate(mot):
            cx = m_x + (i if info["dir"] == "H" else 0)
            cy = m_y + (i if info["dir"] == "V" else 0)
            
            if (cx, cy) not in cases:
                cases[(cx, cy)] = {"lettre": char, "trouve": False, "surbrillance": False, "releve": False}
            
            if est_trouve:
                cases[(cx, cy)]["trouve"] = True
            if est_en_surbrillance and not est_trouve:
                cases[(cx, cy)]["surbrillance"] = True
            if char in session["lettres_relevees"]:
                cases[(cx, cy)]["releve"] = True

    # 2. Dessiner le quadrillage des cases actives
    for (cx, cy), data in cases.items():
        px = margin + cx * cell_size
        py = margin + cy * cell_size

        # Déterminer la couleur de fond
        bg_color = COLOR_BG_CASE
        if data["surbrillance"]:
            bg_color = COLOR_BG_HIGHLIGHT
        elif data["trouve"]:
            bg_color = COLOR_BG_REVEALED

        # Dessin du rectangle de la case
        draw.rectangle([px, py, px + cell_size, py + cell_size], fill=bg_color, outline=COLOR_BORDER, width=2)

        # Afficher la lettre si le mot est trouvé OU si la lettre a été révélée
        if data["trouve"] or data["releve"]:
            bbox = font_letter.getbbox(data["lettre"])
            w = bbox[2] - bbox[0]
            h = bbox[3] - bbox[1]
            draw.text((px + (cell_size - w) / 2, py + (cell_size - h) / 2 - 3), data["lettre"], fill=COLOR_TEXT, font=font_letter)

    # 3. Dessiner les numéros d'en-tête (Orange = H, Bleu = V)
    for num, info in session["mots"].items():
        m_x, m_y = info["x"], info["y"]
        bg_num = COLOR_NUM_H if info["dir"] == "H" else COLOR_NUM_V

        if info["dir"] == "H":
            nx = margin + (m_x - 1) * cell_size
            ny = margin + m_y * cell_size
        else:
            nx = margin + m_x * cell_size
            ny = margin + (m_y - 1) * cell_size

        draw.rectangle([nx, ny, nx + cell_size, ny + cell_size], fill=bg_num)
        txt = str(num)
        bbox = font_num.getbbox(txt)
        w = bbox[2] - bbox[0]
        h = bbox[3] - bbox[1]
        draw.text((nx + (cell_size - w) / 2, ny + (cell_size - h) / 2 - 2), txt, fill="#FFFFFF", font=font_num)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return buf

# ==============================================================================
# COMMANDES BOT DISCORD
# ==============================================================================

@bot.tree.command(name="slam_demarrer", description="Initialise et affiche une nouvelle grille de Slam.")
@app_commands.check(est_orga_ou_admin)
async def slam_demarrer(interaction: discord.Interaction):
    SESSION_SLAM[interaction.channel_id] = initialiser_session()
    buf = generer_image_grille_slam(SESSION_SLAM[interaction.channel_id])
    fichier = discord.File(buf, filename="grille_slam.png")

    embed = discord.Embed(
        title="🧩 LA GRILLE DE SLAM EST PRÊTE",
        description="Les organisateurs peuvent proposer une lettre ou valider un mot.",
        color=discord.Color.gold()
    )
    embed.set_image(url="attachment://grille_slam.png")
    await interaction.response.send_message(file=fichier, embed=embed)


@bot.tree.command(name="slam_reveler_lettre", description="Révèle une lettre et met en surbrillance les mots concernés non devinés.")
@app_commands.describe(lettre="La lettre proposée par le candidat (ex: A, E, R...)")
@app_commands.check(est_orga_ou_admin)
async def slam_reveler_lettre(interaction: discord.Interaction, lettre: str):
    cid = interaction.channel_id
    if cid not in SESSION_SLAM:
        await interaction.response.send_message("❌ Aucune session Slam active ici. Lance `/slam_demarrer`.", ephemeral=True)
        return

    session = SESSION_SLAM[cid]
    lettre = lettre.upper().strip()

    if len(lettre) != 1 or not lettre.isalpha():
        await interaction.response.send_message("❌ Donne une seule lettre alphabétique.", ephemeral=True)
        return

    session["lettres_relevees"].add(lettre)
    session["lettre_surbrillance"] = lettre

    # Trouver les mots non devinés qui contiennent cette lettre
    mots_touches = []
    for num, info in session["mots"].items():
        if not info["trouve"] and lettre in info["mot"]:
            mots_touches.append(num)

    session["mots_surbrillance"] = mots_touches

    buf = generer_image_grille_slam(session)
    fichier = discord.File(buf, filename="grille_slam.png")

    txt_mots = ", ".join([f"**#{n}**" for n in mots_touches]) if mots_touches else "Aucun"

    embed = discord.Embed(
        title=f"🔤 LETTRE PROPOSÉE : **{lettre}**",
        description=(
            f"La lettre **{lettre}** a été insérée dans la grille !\n\n"
            f"💡 **Mots éclairés contenant cette lettre :** {txt_mots}"
        ),
        color=discord.Color.yellow()
    )
    embed.set_image(url="attachment://grille_slam.png")
    await interaction.response.send_message(file=fichier, embed=embed)


@bot.tree.command(name="slam_valider_mot", description="Valide et découvre un mot trouvé par un candidat.")
@app_commands.describe(numero="Numéro du mot dans la grille (1 à 11)")
@app_commands.check(est_orga_ou_admin)
async def slam_valider_mot(interaction: discord.Interaction, numero: int):
    cid = interaction.channel_id
    if cid not in SESSION_SLAM:
        await interaction.response.send_message("❌ Aucune session Slam active ici.", ephemeral=True)
        return

    session = SESSION_SLAM[cid]
    if numero not in session["mots"]:
        await interaction.response.send_message("❌ Numéro de mot invalide (1 à 11).", ephemeral=True)
        return

    info_mot = session["mots"][numero]
    if info_mot["trouve"]:
        await interaction.response.send_message(f"⚠️ Le mot #{numero} a déjà été trouvé !", ephemeral=True)
        return

    info_mot["trouve"] = True
    # Retirer ce mot de la surbrillance s'il y était
    if numero in session["mots_surbrillance"]:
        session["mots_surbrillance"].remove(numero)

    buf = generer_image_grille_slam(session)
    fichier = discord.File(buf, filename="grille_slam.png")

    embed = discord.Embed(
        title=f"✅ MOT #{numero} TROUVÉ !",
        description=f"Le mot **{info_mot['mot']}** a été révélé dans la grille !",
        color=discord.Color.green()
    )
    embed.set_image(url="attachment://grille_slam.png")
    await interaction.response.send_message(file=fichier, embed=embed)



# ==============================================================================
# DESTINATION X : SAUVEGARDE PERSISTANTE (ANTI-CRASH ET ANTI-DOUBLON)
#
# Étapes autorisées : 1, 2, 3, Finale 1, Finale 2, Finale 3, Finale 4 (liste DESTINATION_ETAPES_AUTORISEES).
# Fichiers d'indices (dans le dossier du bot) : "Etape 1 Indice 1.png" ou "Finale 1 Indice 1.png"
# (majuscules indifférentes, une suite après le numéro est permise : "Finale 1 Indice 3 Rome.jpg").
# Chaque confessionnal avance à son rythme : un candidat peut être en Finale 1 pendant
# qu'un autre est en Finale 2. Chaque étape jouée est gardée pour le bilan.
# ==============================================================================
FICHIER_SAUVEGARDE = "destination_sessions.json"
DESTINATION_DUREE_SEC = 60 * 60       # temps max pour répondre (1h)
DESTINATION_INTERVALLE_MIN = 5        # minutes entre deux indices
DESTINATION_NB_INDICES = 6
# Seules étapes autorisées (menu déroulant dans Discord)
DESTINATION_ETAPES_AUTORISEES = ["1", "2", "3", "Finale 1", "Finale 2", "Finale 3", "Finale 4"]
# Infos affichées au candidat pour chaque étape : (lieu de départ ou None, durée du trajet)
DESTINATION_INFOS_ETAPES = {
    "1":        ("Allianz Arena", "entre 3h et 5h"),
    "2":        ("FIFA Museum", "entre 4h30 et 6h"),
    "3":        ("Stade Luigi Ferraris", "entre 7h et 10h"),
    "Finale 1": ("Stade Olympique de Nouakchott", "entre 26h et 29h"),
    "Finale 2": (None, "entre 11h et 15h"),
    "Finale 3": (None, "entre 11h et 17h"),
    "Finale 4": (None, "entre 5h et 7h"),
}


def destination_texte_infos(etape: str) -> str:
    """Lignes « Départ / Trajet » de l'étape (vide si l'étape n'a pas d'infos)."""
    infos = next((v for k, v in DESTINATION_INFOS_ETAPES.items() if k.lower() == etape.lower()), None)
    if not infos:
        return ""
    depart, trajet = infos
    lignes = []
    if depart:
        lignes.append(f"🛫 **Départ :** {depart}")
    if trajet:
        lignes.append(f"🕒 **Trajet :** {trajet}")
    return "\n".join(lignes)


DESTINATION_CHOIX_ETAPES = [
    app_commands.Choice(name=(f"Étape {e}" if e.isdigit() else e), value=e) for e in DESTINATION_ETAPES_AUTORISEES
]

# Une session par (salon, étape) : clé "salon_id|etape normalisée"
SESSION_DESTINATION = {}
# Étape en cours dans chaque salon : {salon_id: clé}
DESTINATION_ACTIVE = {}


def destination_nom_etape(etape) -> str:
    """'finale  1' -> 'Finale 1' ; '2' -> '2'."""
    nom = " ".join(str(etape).split())
    return nom[:1].upper() + nom[1:] if nom else nom


def destination_cle(cid: int, etape) -> str:
    return f"{cid}|{destination_nom_etape(etape).lower()}"


def destination_session_du_salon(cid: int):
    cle = DESTINATION_ACTIVE.get(cid)
    return SESSION_DESTINATION.get(cle) if cle else None


def sauvegarder_sessions():
    """Sauvegarde l'état actuel des sessions dans un fichier JSON."""
    data = {"version": 2, "actives": {str(cid): cle for cid, cle in DESTINATION_ACTIVE.items()}, "etapes": {}}
    for cle, s in SESSION_DESTINATION.items():
        data["etapes"][cle] = {
            "salon": s["salon"],
            "etape": s["etape"],
            "intervalle_minutes": s.get("intervalle_minutes", DESTINATION_INTERVALLE_MIN),
            "active": s["active"],
            "joueurs": {
                str(uid): {
                    "debut": j["debut"].isoformat(),
                    "reponse": j["reponse"],
                    "temps_ecoule_sec": j["temps_ecoule_sec"],
                    "indices_envoyes": sorted(j.get("indices_envoyes", set()))
                }
                for uid, j in s["joueurs"].items()
            }
        }
    tmp = FICHIER_SAUVEGARDE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=4, ensure_ascii=False)
    os.replace(tmp, FICHIER_SAUVEGARDE)


def _destination_joueurs_depuis_json(joueurs: dict) -> dict:
    return {
        int(uid_str): {
            "debut": datetime.datetime.fromisoformat(j["debut"]),
            "reponse": j["reponse"],
            "temps_ecoule_sec": j["temps_ecoule_sec"],
            "indices_envoyes": set(j.get("indices_envoyes", [])),
            "tache_indices": None
        }
        for uid_str, j in joueurs.items()
    }


def charger_sessions():
    """Charge les sessions sauvegardées au démarrage du bot (compatible ancien format)."""
    if not os.path.exists(FICHIER_SAUVEGARDE):
        return
    try:
        with open(FICHIER_SAUVEGARDE, "r", encoding="utf-8") as f:
            data = json.load(f)

        if data.get("version") == 2:
            for cle, s in data.get("etapes", {}).items():
                SESSION_DESTINATION[cle] = {
                    "salon": s["salon"],
                    "etape": s["etape"],
                    "intervalle_minutes": s.get("intervalle_minutes", DESTINATION_INTERVALLE_MIN),
                    "active": s["active"],
                    "joueurs": _destination_joueurs_depuis_json(s.get("joueurs", {}))
                }
            for cid_str, cle in data.get("actives", {}).items():
                if cle in SESSION_DESTINATION:
                    DESTINATION_ACTIVE[int(cid_str)] = cle
            return

        # Ancien format : {salon_id: {"etape": 1, ...}}
        for cid_str, s in data.items():
            cid = int(cid_str)
            cle = destination_cle(cid, s["etape"])
            SESSION_DESTINATION[cle] = {
                "salon": cid,
                "etape": destination_nom_etape(s["etape"]),
                "intervalle_minutes": s.get("intervalle_minutes", DESTINATION_INTERVALLE_MIN),
                "active": s["active"],
                "joueurs": _destination_joueurs_depuis_json(s.get("joueurs", {}))
            }
            DESTINATION_ACTIVE[cid] = cle
    except Exception as e:
        print(f"⚠️ Erreur lors du chargement de la sauvegarde Destination X : {e}")


# ==============================================================================
# GESTION DES INDICES & RÉSILIENCE
# ==============================================================================

def _destination_dossiers():
    dossiers = [os.getcwd()]
    try:
        d = os.path.dirname(os.path.abspath(__file__))
        if d not in dossiers:
            dossiers.append(d)
    except NameError:
        pass
    return dossiers


def trouver_fichier_indice(etape, indice: int) -> str | None:
    """Cherche 'Etape <etape> Indice <n>.*' ou '<etape> Indice <n>.*' (majuscules indifférentes)."""
    nom = re.escape(destination_nom_etape(etape))
    motif = re.compile(rf"^(?:etape\s+)?{nom}\s+indice\s+{indice}(?:\s+.*)?\.[a-z0-9]+$", re.IGNORECASE)
    for dossier in _destination_dossiers():
        try:
            fichiers = sorted(os.listdir(dossier))
        except OSError:
            continue
        for f in fichiers:
            if motif.match(f) and not f.endswith(".tmp"):
                return os.path.join(dossier, f)
    return None


def destination_etapes_disponibles() -> list[str]:
    """Noms d'étapes trouvés d'après les fichiers 'xxx Indice 1.*' présents."""
    motif = re.compile(r"^(?:etape\s+)?(.+?)\s+indice\s+1(?:\s+.*)?\.[a-z0-9]+$", re.IGNORECASE)
    noms = {}
    for dossier in _destination_dossiers():
        try:
            for f in os.listdir(dossier):
                m = motif.match(f)
                if m:
                    n = destination_nom_etape(m.group(1))
                    noms.setdefault(n.lower(), n)
        except OSError:
            continue

    def tri(n):
        return (0, int(n), "") if n.isdigit() else (1, 0, n.lower())
    return sorted(noms.values(), key=tri)


async def relancer_boucles_indices_apres_crash(bot: commands.Bot):
    """Au démarrage du bot, relance l'envoi d'indices pour tous les joueurs encore actifs."""
    charger_sessions()
    maintenant = datetime.datetime.now(datetime.timezone.utc)

    for cle, s in SESSION_DESTINATION.items():
        if not s["active"]:
            continue
        channel = bot.get_channel(s["salon"])
        if not channel:
            continue
        for uid, j in s["joueurs"].items():
            if j["reponse"] is None and (maintenant - j["debut"]).total_seconds() < DESTINATION_DUREE_SEC:
                if j.get("tache_indices") is None or j["tache_indices"].done():
                    j["tache_indices"] = asyncio.create_task(boucle_indices_confessionnal(channel, uid, cle))


async def boucle_indices_confessionnal(channel: discord.TextChannel, user_id: int, cle: str):
    """Parcourt les indices de 1 à 6 et attend le moment exact défini par l'intervalle."""
    try:
        for idx in range(1, DESTINATION_NB_INDICES + 1):
            session = SESSION_DESTINATION.get(cle)
            if not session or not session["active"] or user_id not in session["joueurs"]:
                break

            infos_joueur = session["joueurs"][user_id]
            if infos_joueur["reponse"] is not None:
                break

            indices_envoyes = infos_joueur.setdefault("indices_envoyes", set())
            intervalle_sec = session.get("intervalle_minutes", DESTINATION_INTERVALLE_MIN) * 60
            temps_cible_sec = (idx - 1) * intervalle_sec
            temps_ecoule = (datetime.datetime.now(datetime.timezone.utc) - infos_joueur["debut"]).total_seconds()

            if temps_ecoule >= DESTINATION_DUREE_SEC:
                break

            if temps_ecoule < temps_cible_sec:
                await asyncio.sleep(temps_cible_sec - temps_ecoule)

            # Re-vérifier après l'attente
            session = SESSION_DESTINATION.get(cle)
            if not session or not session["active"] or infos_joueur["reponse"] is not None:
                break

            if idx not in indices_envoyes:
                etape = session["etape"]
                fichier_path = trouver_fichier_indice(etape, idx)
                titre_etape = f"ÉTAPE {etape}" if etape.isdigit() else etape.upper()
                embed = discord.Embed(
                    title=f"🧭 DESTINATION X — {titre_etape}",
                    description=f"📍 **Indice #{idx} / {DESTINATION_NB_INDICES}**",
                    color=discord.Color.blue()
                )

                if fichier_path and os.path.exists(fichier_path):
                    nom_fichier = os.path.basename(fichier_path)
                    fichier_discord = discord.File(fichier_path, filename=nom_fichier)
                    if nom_fichier.lower().endswith((".png", ".jpg", ".jpeg", ".gif", ".webp")):
                        embed.set_image(url=f"attachment://{nom_fichier}")
                    else:
                        # .html, .pdf, .mp3, .mp4... : envoyé en pièce jointe à ouvrir
                        embed.description += "\n📎 *Ouvre le fichier joint ci-dessous.*"
                    await channel.send(embed=embed, file=fichier_discord)
                else:
                    embed.description += f"\n⚠️ *(Fichier d'indice `{etape} Indice {idx}` introuvable)*"
                    await channel.send(embed=embed)

                indices_envoyes.add(idx)
                sauvegarder_sessions()

    except asyncio.CancelledError:
        pass


def _destination_titre(etape: str) -> str:
    return f"ÉTAPE {etape}" if etape.isdigit() else etape.upper()


# ==============================================================================
# COMMANDES DU BOT
# ==============================================================================

@bot.tree.command(name="destination_ouvrir_etape", description="Ouvre une étape de Destination X dans ce confessionnal (ex : 1, 2, 3, Finale 1).")
@app_commands.describe(
    etape="Étape à ouvrir",
    intervalle_minutes="Temps en minutes entre chaque indice (par défaut : 5)",
    forcer="Passer à cette étape même si le candidat n'a pas fini la précédente"
)
@app_commands.choices(etape=DESTINATION_CHOIX_ETAPES)
@app_commands.check(est_orga_ou_admin)
async def destination_ouvrir_etape(
    interaction: discord.Interaction,
    etape: app_commands.Choice[str],
    intervalle_minutes: app_commands.Range[int, 1, 60] = DESTINATION_INTERVALLE_MIN,
    forcer: bool = False
):
    cid = interaction.channel_id
    etape = destination_nom_etape(etape.value if isinstance(etape, app_commands.Choice) else etape)
    if etape.lower() not in [e.lower() for e in DESTINATION_ETAPES_AUTORISEES]:
        await interaction.response.send_message(
            "❌ Étape inconnue. Choisis : " + ", ".join(DESTINATION_ETAPES_AUTORISEES) + ".", ephemeral=True)
        return
    cle = destination_cle(cid, etape)

    # Étape précédente de ce salon encore en cours ?
    precedente = destination_session_du_salon(cid)
    if precedente and DESTINATION_ACTIVE.get(cid) != cle:
        maintenant = datetime.datetime.now(datetime.timezone.utc)
        en_cours = [uid for uid, j in precedente["joueurs"].items()
                    if j["reponse"] is None and (maintenant - j["debut"]).total_seconds() < DESTINATION_DUREE_SEC]
        if en_cours and precedente["active"] and not forcer:
            await interaction.response.send_message(
                f"⚠️ Le candidat n'a pas encore répondu à **{precedente['etape']}**. "
                "Attends sa réponse, ou relance avec `forcer: True` (ses indices s'arrêteront).",
                ephemeral=True
            )
            return
        for uid in en_cours:
            tache = precedente["joueurs"][uid].get("tache_indices")
            if tache and not tache.done():
                tache.cancel()

    if cle in SESSION_DESTINATION:
        # Réouverture : on garde les résultats déjà enregistrés
        SESSION_DESTINATION[cle]["active"] = True
        SESSION_DESTINATION[cle]["intervalle_minutes"] = intervalle_minutes
    else:
        SESSION_DESTINATION[cle] = {
            "salon": cid,
            "etape": etape,
            "intervalle_minutes": intervalle_minutes,
            "active": True,
            "joueurs": {}
        }
    DESTINATION_ACTIVE[cid] = cle
    sauvegarder_sessions()

    manquants = [i for i in range(1, DESTINATION_NB_INDICES + 1) if not trouver_fichier_indice(etape, i)]
    duree_txt = f"{DESTINATION_DUREE_SEC // 3600}h" if DESTINATION_DUREE_SEC % 3600 == 0 else f"{DESTINATION_DUREE_SEC // 60} min"

    embed = discord.Embed(
        title=f"🚀 DESTINATION X — {_destination_titre(etape)} DISPONIBLE",
        description=(
            f"L'étape **{etape}** est prête pour ce confessionnal.\n\n"
            + (destination_texte_infos(etape) + "\n\n" if destination_texte_infos(etape) else "")
            + "▶️ Utilise `/lancer_destination_x` dès que tu souhaites commencer.\n"
            f"⏳ À partir du lancement, tu as **{duree_txt}** pour donner ta réponse.\n"
            f"📍 Tu recevras **{DESTINATION_NB_INDICES} indices ici** (1 toutes les **{intervalle_minutes} min**).\n"
            "📝 Utilise `/repondre_destination` pour valider ta localisation."
        ),
        color=discord.Color.gold()
    )
    await interaction.response.send_message(embed=embed)
    if manquants:
        await interaction.followup.send(
            f"⚠️ Fichiers introuvables pour **{etape}** : indice(s) {', '.join(map(str, manquants))}. "
            f"Nom attendu : `{etape} Indice 1.png` (ou `Etape {etape} Indice 1.png`) à côté de bot.py.",
            ephemeral=True
        )


@bot.tree.command(name="lancer_destination_x", description="Démarre ton épreuve, le chrono et la réception des indices.")
async def lancer_destination_x(interaction: discord.Interaction):
    cid = interaction.channel_id
    session = destination_session_du_salon(cid)
    if not session or not session["active"]:
        await interaction.response.send_message("❌ Aucune étape de Destination X n'est active ici.", ephemeral=True)
        return

    uid = interaction.user.id
    if uid in session["joueurs"]:
        await interaction.response.send_message(f"⚠️ Tu as déjà lancé ton épreuve pour **{session['etape']}** !", ephemeral=True)
        return

    session["joueurs"][uid] = {
        "debut": datetime.datetime.now(datetime.timezone.utc),
        "reponse": None,
        "temps_ecoule_sec": None,
        "tache_indices": None,
        "indices_envoyes": set()
    }
    sauvegarder_sessions()

    fin = int(time.time() + DESTINATION_DUREE_SEC)
    infos = destination_texte_infos(session["etape"])
    await interaction.response.send_message(
        f"✅ **Épreuve lancée : {_destination_titre(session['etape'])} !** Fin du chrono <t:{fin}:R>.\n"
        + (infos + "\n" if infos else "")
        + "Voici ton premier indice ci-dessous :"
    )
    cle = DESTINATION_ACTIVE[cid]
    session["joueurs"][uid]["tache_indices"] = asyncio.create_task(
        boucle_indices_confessionnal(interaction.channel, uid, cle)
    )


@bot.tree.command(name="repondre_destination", description="Envoie ta proposition finale pour l'étape.")
@app_commands.describe(proposition="Ta réponse ou localisation finale")
async def repondre_destination(interaction: discord.Interaction, proposition: str):
    cid = interaction.channel_id
    session = destination_session_du_salon(cid)
    if not session or not session["active"]:
        await interaction.response.send_message("❌ Aucune étape active ici.", ephemeral=True)
        return

    uid = interaction.user.id
    if uid not in session["joueurs"]:
        await interaction.response.send_message("❌ Tu n'as pas encore lancé ton épreuve avec `/lancer_destination_x`.", ephemeral=True)
        return

    infos_joueur = session["joueurs"][uid]
    if infos_joueur["reponse"] is not None:
        await interaction.response.send_message("⚠️ Tu as déjà enregistré ta réponse finale pour cette étape !", ephemeral=True)
        return

    duree_sec = (datetime.datetime.now(datetime.timezone.utc) - infos_joueur["debut"]).total_seconds()
    if duree_sec > DESTINATION_DUREE_SEC:
        await interaction.response.send_message(
            f"❌ **Temps dépassé !** Tu as mis {int(duree_sec // 60)} minutes. Ta réponse ne peut plus être prise en compte.",
            ephemeral=True
        )
        return

    infos_joueur["reponse"] = proposition
    infos_joueur["temps_ecoule_sec"] = duree_sec
    sauvegarder_sessions()

    if infos_joueur.get("tache_indices"):
        infos_joueur["tache_indices"].cancel()

    mins, secs = int(duree_sec // 60), int(duree_sec % 60)
    embed_validation = discord.Embed(
        title=f"🎯 RÉPONSE ENREGISTRÉE — {_destination_titre(session['etape'])}",
        description=(
            f"📝 **Proposition :** `{proposition}`\n"
            f"⏱️ **Temps écoulé :** {mins} min {secs} sec"
        ),
        color=discord.Color.green()
    )
    await interaction.response.send_message(embed=embed_validation)


async def destination_annuler_dans_salon(interaction: discord.Interaction):
    """Efface l'étape en cours de ce seul confessionnal (comme si elle n'avait jamais été ouverte)."""
    cid = interaction.channel_id
    cle = DESTINATION_ACTIVE.get(cid)
    session = SESSION_DESTINATION.get(cle) if cle else None
    if not session:
        await interaction.response.send_message("❌ Aucune étape de Destination X dans ce confessionnal.", ephemeral=True)
        return

    perdus = []
    for uid, data in session["joueurs"].items():
        tache = data.get("tache_indices")
        if tache and not tache.done():
            tache.cancel()
        if data["reponse"] is not None:
            membre = interaction.guild.get_member(uid)
            perdus.append(f"{membre.display_name if membre else uid} : « {data['reponse']} »")

    del SESSION_DESTINATION[cle]
    # On revient à la dernière autre étape jouée dans ce salon, s'il y en a une (sans la rouvrir)
    autres = [k for k, s_ in SESSION_DESTINATION.items() if s_["salon"] == cid]
    if autres:
        DESTINATION_ACTIVE[cid] = autres[-1]
    else:
        DESTINATION_ACTIVE.pop(cid, None)
    sauvegarder_sessions()

    msg = (f"🗑️ Étape **{session['etape']}** annulée dans ce confessionnal uniquement. "
           "Les autres confessionnaux ne sont pas touchés. Ouvre la bonne étape avec `/destination_ouvrir_etape`.")
    if perdus:
        msg += "\n⚠️ Réponse effacée : " + " ; ".join(perdus)
    await interaction.response.send_message(msg, ephemeral=True)
    try:
        await interaction.channel.send(f"🛑 L'étape **{session['etape']}** a été annulée par un orga. Attends la suite !")
    except discord.HTTPException:
        pass


@bot.tree.command(name="destination_fermer_etape", description="Ferme une étape partout avec bilan, ou annule l'étape de CE confessionnal (erreur).")
@app_commands.describe(
    etape="Étape à fermer (par défaut : celle en cours dans ce salon)",
    annuler_ici="Annule seulement l'étape en cours dans CE confessionnal (erreur d'ouverture) : effacée, sans bilan"
)
@app_commands.choices(etape=DESTINATION_CHOIX_ETAPES)
@app_commands.check(est_orga_ou_admin)
async def destination_fermer_etape(interaction: discord.Interaction, etape: app_commands.Choice[str] = None, annuler_ici: bool = False):
    if isinstance(etape, app_commands.Choice):
        etape = etape.value
    if annuler_ici:
        await destination_annuler_dans_salon(interaction)
        return

    if etape is None:
        courante = destination_session_du_salon(interaction.channel_id)
        if not courante:
            await interaction.response.send_message(
                "❌ Précise l'étape à fermer (ex : `/destination_fermer_etape etape: Finale 1`).", ephemeral=True)
            return
        etape = courante["etape"]
    etape = destination_nom_etape(etape)

    sessions = [s for s in SESSION_DESTINATION.values() if s["etape"].lower() == etape.lower()]
    if not sessions:
        await interaction.response.send_message(f"❌ Aucune session trouvée pour **{etape}**.", ephemeral=True)
        return

    lignes = []
    for s in sessions:
        s["active"] = False
        for uid, data in s["joueurs"].items():
            tache = data.get("tache_indices")
            if tache and not tache.done():
                tache.cancel()
            membre = interaction.guild.get_member(uid)
            nom = membre.display_name if membre else f"<@{uid}>"
            if data["reponse"] is not None:
                t = data["temps_ecoule_sec"]
                lignes.append((t, f"✅ **{nom}** : `{data['reponse']}` *(en {int(t // 60)}m {int(t % 60)}s)*"))
            else:
                lignes.append((float("inf"), f"❌ **{nom}** : *Pas de réponse enregistrée*"))
    sauvegarder_sessions()

    lignes.sort(key=lambda x: x[0])
    texte = "\n".join(l for _, l in lignes) if lignes else "Aucun joueur n'a lancé cette étape."
    pas_lance = sum(1 for s in sessions if not s["joueurs"])
    if pas_lance:
        texte += f"\n\n*{pas_lance} confessionnal(aux) ouvert(s) sans lancement.*"

    embed = discord.Embed(
        title=f"🔒 BILAN GLOBAL — DESTINATION X ({_destination_titre(etape)})",
        description=f"📊 **Résultats de tous les confessionnaux :**\n\n{texte}"[:4000],
        color=discord.Color.red()
    )
    await interaction.response.send_message(embed=embed)


# ==============================================================================
# DESTINATION X : FINALE EN 4 ÉTAPES ENCHAÎNÉES (Finale 1 → 2 → 3 → 4)
#
# /destination_finale (orga, dans le confessionnal du candidat) :
#  - ouvre "Finale 1" ; le candidat a X min (5 par défaut) pour taper /lancer_destination_x,
#    sinon l'étape démarre automatiquement ;
#  - quand il répond (/repondre_destination), la "Finale 2" s'ouvre, avec le même délai, etc. ;
#  - à la fin : récapitulatif des réponses + somme des temps EFFECTIFS (de chaque lancement
#    à chaque réponse ; les pauses entre étapes ne sont pas comptées).
# Étape sans réponse au bout du temps max : l'étape est comptée au temps max et on passe à la suivante.
# Pour interrompre : /destination_fermer_etape (étape en cours) -> récap partiel.
# ==============================================================================
FINALE_NB_ETAPES = 4
FINALE_POLL_SEC = 2
FINALES_EN_COURS = {}   # {salon_id: {"task": asyncio.Task, "uid": int}}


class _FinaleInterrompue(Exception):
    pass


def _finale_duree_txt(sec: float) -> str:
    sec = int(round(sec))
    h, reste = divmod(sec, 3600)
    m, s = divmod(reste, 60)
    if h:
        return f"{h} h {m:02d} min {s:02d} s"
    return f"{m} min {s:02d} s"


def _finale_creer_joueur(session: dict, uid: int) -> dict:
    session["joueurs"][uid] = {
        "debut": datetime.datetime.now(datetime.timezone.utc),
        "reponse": None,
        "temps_ecoule_sec": None,
        "tache_indices": None,
        "indices_envoyes": set()
    }
    sauvegarder_sessions()
    return session["joueurs"][uid]


def _finale_clore_session(cle: str, uid: int):
    """Arrête les indices et désactive l'étape (sans toucher aux résultats gardés pour le bilan)."""
    session = SESSION_DESTINATION.get(cle)
    if not session:
        return
    j = session["joueurs"].get(uid)
    if j:
        tache = j.get("tache_indices")
        if tache and not tache.done():
            tache.cancel()
    session["active"] = False
    sauvegarder_sessions()


async def _finale_envoyer_recap(channel, uid: int, resultats: list, interrompue: bool):
    lignes = []
    total = 0.0
    for r in resultats:
        total += r["temps"]
        if r["statut"] == "ok":
            rep = str(r["reponse"]).replace("`", "'")[:200]
            lignes.append(f"✅ **{r['etape']}** — `{rep}`\n┗ ⏱️ {_finale_duree_txt(r['temps'])}")
        else:
            lignes.append(
                f"⌛ **{r['etape']}** — *Pas de réponse (temps écoulé)*\n"
                f"┗ ⏱️ {_finale_duree_txt(r['temps'])} *(temps max compté)*"
            )
    for n in range(len(resultats) + 1, FINALE_NB_ETAPES + 1):
        lignes.append(f"⏸️ **Finale {n}** — *Non jouée*")

    titre = "🏁 RÉCAPITULATIF DE LA FINALE — DESTINATION X"
    if interrompue:
        titre += " (INTERROMPUE)"
    embed = discord.Embed(
        title=titre,
        description=(
            f"👤 Candidat : <@{uid}>\n\n" + "\n".join(lignes) +
            f"\n\n⏱️ **Temps total effectif : {_finale_duree_txt(total)}**\n"
            "*Somme des temps de chaque étape (du lancement à la réponse), sans les pauses entre étapes.*"
        )[:4000],
        color=discord.Color.red() if interrompue else discord.Color.gold()
    )
    await channel.send(embed=embed)


async def _finale_orchestrateur(channel, uid: int, delai_sec: int, intervalle_min: int):
    cid = channel.id
    resultats = []
    cle_prec = None
    interrompue = False
    try:
        for n in range(1, FINALE_NB_ETAPES + 1):
            etape = f"Finale {n}"
            if cle_prec:
                _finale_clore_session(cle_prec, uid)

            # --- Ouverture de l'étape (équivalent de /destination_ouvrir_etape) ---
            cle = destination_cle(cid, etape)
            SESSION_DESTINATION[cle] = {
                "salon": cid,
                "etape": etape,
                "intervalle_minutes": intervalle_min,
                "active": True,
                "joueurs": {}
            }
            DESTINATION_ACTIVE[cid] = cle
            sauvegarder_sessions()
            session = SESSION_DESTINATION[cle]
            cle_prec = cle

            deadline = int(time.time() + delai_sec)
            duree_txt = (f"{DESTINATION_DUREE_SEC // 3600}h" if DESTINATION_DUREE_SEC % 3600 == 0
                         else f"{DESTINATION_DUREE_SEC // 60} min")
            infos = destination_texte_infos(etape)
            embed = discord.Embed(
                title=f"🏁 FINALE — ÉTAPE {n}/{FINALE_NB_ETAPES}",
                description=(
                    (infos + "\n\n" if infos else "")
                    + "▶️ Utilise `/lancer_destination_x` quand tu es prêt.\n"
                    f"⏰ Sans lancement de ta part <t:{deadline}:R>, l'étape démarre **automatiquement**.\n"
                    f"⏳ Une fois lancée, tu as **{duree_txt}** pour répondre avec `/repondre_destination`.\n"
                    f"📍 **{DESTINATION_NB_INDICES} indices** (1 toutes les **{intervalle_min} min**).\n"
                    "⏱️ Seul le temps effectif de chaque étape compte dans ton total."
                ),
                color=discord.Color.gold()
            )
            await channel.send(content=f"<@{uid}>", embed=embed)

            # --- Attente du lancement (manuel, sinon automatique) ---
            while True:
                session = SESSION_DESTINATION.get(cle)
                if session is None or not session["active"]:
                    raise _FinaleInterrompue()
                if uid in session["joueurs"]:
                    break
                if time.time() >= deadline:
                    j_auto = _finale_creer_joueur(session, uid)
                    fin = int(time.time() + DESTINATION_DUREE_SEC)
                    await channel.send(
                        f"⏰ **Délai écoulé : {_destination_titre(etape)} démarre automatiquement !** "
                        f"Fin du chrono <t:{fin}:R>.\nVoici ton premier indice ci-dessous :"
                    )
                    j_auto["tache_indices"] = asyncio.create_task(
                        boucle_indices_confessionnal(channel, uid, cle)
                    )
                    break
                await asyncio.sleep(FINALE_POLL_SEC)

            # --- Attente de la réponse (ou du temps max) ---
            j = session["joueurs"][uid]
            while j["reponse"] is None:
                if SESSION_DESTINATION.get(cle) is not session or not session["active"]:
                    raise _FinaleInterrompue()
                ecoule = (datetime.datetime.now(datetime.timezone.utc) - j["debut"]).total_seconds()
                if ecoule >= DESTINATION_DUREE_SEC:
                    break
                await asyncio.sleep(FINALE_POLL_SEC)

            if j["reponse"] is not None:
                resultats.append({"etape": etape, "statut": "ok", "reponse": j["reponse"],
                                  "temps": j["temps_ecoule_sec"] or 0})
            else:
                tache = j.get("tache_indices")
                if tache and not tache.done():
                    tache.cancel()
                resultats.append({"etape": etape, "statut": "timeout", "reponse": None,
                                  "temps": DESTINATION_DUREE_SEC})
                await channel.send(f"⌛ **Temps écoulé pour {_destination_titre(etape)} !** Aucune réponse enregistrée.")

        if cle_prec:
            _finale_clore_session(cle_prec, uid)

    except _FinaleInterrompue:
        interrompue = True
        await channel.send("🛑 La finale a été interrompue par un orga.")
    except asyncio.CancelledError:
        raise
    except Exception as e:
        interrompue = True
        print(f"❌ Erreur dans la finale Destination X : {e}")
        try:
            await channel.send(f"❌ Erreur interne pendant la finale : `{e}`")
        except Exception:
            pass
    finally:
        FINALES_EN_COURS.pop(cid, None)

    try:
        await _finale_envoyer_recap(channel, uid, resultats, interrompue)
    except Exception as e:
        print(f"❌ Erreur d'envoi du récap de finale : {e}")


@bot.tree.command(
    name="destination_finale",
    description="Lance les 4 étapes de la finale de Destination X pour un candidat, avec récap et temps total."
)
@app_commands.describe(
    candidat="Le candidat de ce confessionnal qui joue la finale",
    delai_minutes="Temps laissé pour lancer chaque étape avant démarrage automatique (par défaut : 5)",
    intervalle_minutes="Temps en minutes entre chaque indice (par défaut : 5)",
    reinitialiser="Efface d'anciens résultats Finale 1-4 de CE confessionnal avant de relancer"
)
@app_commands.check(est_orga_ou_admin)
async def destination_finale(
    interaction: discord.Interaction,
    candidat: discord.Member,
    delai_minutes: app_commands.Range[int, 1, 60] = 5,
    intervalle_minutes: app_commands.Range[int, 1, 60] = DESTINATION_INTERVALLE_MIN,
    reinitialiser: bool = False
):
    cid = interaction.channel_id

    en_cours = FINALES_EN_COURS.get(cid)
    if en_cours and not en_cours["task"].done():
        await interaction.response.send_message("⚠️ Une finale est déjà en cours dans ce confessionnal.", ephemeral=True)
        return

    cles_finale = [destination_cle(cid, f"Finale {n}") for n in range(1, FINALE_NB_ETAPES + 1)]
    deja = [c for c in cles_finale if c in SESSION_DESTINATION]
    if deja and not reinitialiser:
        await interaction.response.send_message(
            "⚠️ Des résultats de finale existent déjà dans ce confessionnal. "
            "Relance avec `reinitialiser: True` pour les effacer (les autres confessionnaux ne sont pas touchés).",
            ephemeral=True
        )
        return

    # Une autre étape (non finale) encore en cours dans ce salon ?
    precedente = destination_session_du_salon(cid)
    if precedente and precedente["active"] and DESTINATION_ACTIVE.get(cid) not in deja:
        maintenant = datetime.datetime.now(datetime.timezone.utc)
        non_finis = [u for u, j in precedente["joueurs"].items()
                     if j["reponse"] is None and (maintenant - j["debut"]).total_seconds() < DESTINATION_DUREE_SEC]
        if non_finis:
            await interaction.response.send_message(
                f"⚠️ Le candidat n'a pas encore répondu à **{precedente['etape']}**. "
                "Attends sa réponse, ou annule-la avec `/destination_fermer_etape annuler_ici: True`.",
                ephemeral=True
            )
            return

    for c in deja:
        for j in SESSION_DESTINATION[c]["joueurs"].values():
            tache = j.get("tache_indices")
            if tache and not tache.done():
                tache.cancel()
        del SESSION_DESTINATION[c]
    if deja:
        DESTINATION_ACTIVE.pop(cid, None)
        sauvegarder_sessions()

    manquants = []
    for n in range(1, FINALE_NB_ETAPES + 1):
        absents = [i for i in range(1, DESTINATION_NB_INDICES + 1) if not trouver_fichier_indice(f"Finale {n}", i)]
        if absents:
            manquants.append(f"Finale {n} : indice(s) {', '.join(map(str, absents))}")

    msg = f"🏁 Finale lancée pour {candidat.mention} : 4 étapes enchaînées, récap automatique à la fin."
    if manquants:
        msg += ("\n⚠️ Fichiers d'indices introuvables (ex : `Finale 1 Indice 1.png`) :\n- " + "\n- ".join(manquants))
    await interaction.response.send_message(msg, ephemeral=True)

    task = asyncio.create_task(
        _finale_orchestrateur(interaction.channel, candidat.id, delai_minutes * 60, intervalle_minutes)
    )
    FINALES_EN_COURS[cid] = {"task": task, "uid": candidat.id}


@bot.tree.command(
    name="config_perm_spectateurs",
    description="Autorise le rôle Spectateur aux commandes dans ses salons accessibles."
)
@app_commands.describe(role_spectateur="Le rôle Spectateur du serveur")
@app_commands.check(est_orga_ou_admin)
async def config_perm_spectateurs(
    interaction: discord.Interaction, 
    role_spectateur: discord.Role
):
    await interaction.response.defer(ephemeral=True)
    guild = interaction.guild

    if not guild:
        await interaction.followup.send("❌ Cette commande doit être exécutée dans un serveur.", ephemeral=True)
        return

    compteur_modifies = 0
    compteur_ignores = 0
    erreurs = 0

    for channel in guild.text_channels:
        try:
            # Récupère les permissions effectives du rôle dans ce salon
            permissions = channel.permissions_for(role_spectateur)

            # On vérifie si le spectateur peut VOIR ce salon
            if permissions.view_channel:
                overwrites = channel.overwrites_for(role_spectateur)
                overwrites.use_application_commands = True
                
                await channel.set_permissions(
                    role_spectateur, 
                    overwrite=overwrites, 
                    reason="Activation des commandes d'application dans les salons accessibles aux spectateurs."
                )
                compteur_modifies += 1
            else:
                compteur_ignores += 1

        except Exception as e:
            erreurs += 1

    await interaction.followup.send(
        f"✅ **Configuration terminée !**\n"
        f"▫️ Salons mis à jour : **{compteur_modifies}**\n"
        f"▫️ Salons masqués/ignorés : **{compteur_ignores}**\n"
        f"▫️ Erreurs : **{erreurs}**\n\n"
        f"Les spectateurs peuvent désormais utiliser les commandes d'application uniquement dans les salons qu'ils peuvent voir !",
        ephemeral=True
    )

# ========================================================
# RÉUNIFICATION : CRÉATION DES DUOS MANQUANTS (PAR RÔLES PERSOS)
# À coller dans ton bot (avant bot.run), les imports existent déjà.
# ========================================================

ROLE_CANDIDATS_NAME = "Candidats"


def _trouver_role_perso_strict(member: discord.Member) -> discord.Role | None:
    """Rôle dont le nom == pseudo du membre (le plus fiable)."""
    noms = {nettoyer_texte(member.display_name), nettoyer_texte(member.name)}
    for r in member.roles:
        if not r.is_default() and nettoyer_texte(r.name) in noms:
            return r
    return None


def _roles_autorises_du_salon(channel: discord.abc.GuildChannel, ids_ignores: set[int]) -> set[int]:
    """IDs des rôles qui ont accès explicitement au salon (hors @everyone, Orgas, Spectateurs, rôles bots)."""
    ids = set()
    for cible, ow in channel.overwrites.items():
        if not isinstance(cible, discord.Role):
            continue
        if cible.is_default() or cible.managed or cible.id in ids_ignores:
            continue
        if ow.view_channel is True:
            ids.add(cible.id)
    return ids


@bot.tree.command(
    name="completer_duos_manquants",
    description="Réunification : crée les duos privés manquants entre tous les @Candidats (par rôles persos)."
)
@app_commands.describe(
    nom_categorie="Catégorie où créer les nouveaux duos (une suivante est créée si > 50 salons)",
    role_candidats="Optionnel : rôle des candidats (par défaut : le rôle nommé « Candidats »)",
    simulation="True = affiche seulement le rapport, ne crée rien"
)
@app_commands.check(est_orga_ou_admin)
async def completer_duos_manquants(
    interaction: discord.Interaction,
    nom_categorie: str = "🤝 DUOS RÉUNIFICATION",
    role_candidats: discord.Role = None,
    simulation: bool = False
):
    await interaction.response.defer(ephemeral=True)
    guild = interaction.guild

    # 1. Rôle @Candidats
    if not role_candidats:
        cible = nettoyer_texte(ROLE_CANDIDATS_NAME)
        role_candidats = discord.utils.find(lambda r: nettoyer_texte(r.name) == cible, guild.roles)
    if not role_candidats:
        await interaction.followup.send(f"❌ Rôle **{ROLE_CANDIDATS_NAME}** introuvable.", ephemeral=True)
        return

    # 2. Candidats -> rôle personnel
    persos: dict[int, discord.Role] = {}   # role_id -> Role
    sans_role: list[str] = []
    devines: list[str] = []

    async for member in guild.fetch_members(limit=None):
        if member.bot or role_candidats not in member.roles:
            continue

        r = _trouver_role_perso_strict(member)
        if not r:
            r = trouver_role_personnel(member, None)
            if r and r.id != role_candidats.id:
                devines.append(f"{member.display_name} → {r.name}")
            else:
                r = None

        if r:
            persos[r.id] = r
        else:
            sans_role.append(member.display_name)

    if len(persos) < 2:
        await interaction.followup.send("❌ Moins de 2 rôles personnels trouvés parmi les candidats.", ephemeral=True)
        return

    # 3. Scan de tous les salons textuels : quels duos existent déjà ?
    role_orgas = discord.utils.get(guild.roles, name=ROLE_ORGAS_NAME)
    role_spectateurs = discord.utils.get(guild.roles, name=ROLE_SPECTATEURS_NAME)
    ids_ignores = {r.id for r in (role_orgas, role_spectateurs) if r}

    paires_existantes: set[frozenset] = set()
    for ch in guild.text_channels:
        ids = _roles_autorises_du_salon(ch, ids_ignores)
        # Duo privé = EXACTEMENT 2 rôles autorisés, et les deux sont des rôles persos de candidats
        if len(ids) == 2 and ids <= persos.keys():
            paires_existantes.add(frozenset(ids))

    # 4. Paires manquantes
    toutes = list(itertools.combinations(persos.values(), 2))
    manquantes = [(a, b) for a, b in toutes if frozenset((a.id, b.id)) not in paires_existantes]

    rapport = (
        f"👥 **Candidats :** {len(persos)} rôles persos\n"
        f"🔗 **Duos possibles :** {len(toutes)}\n"
        f"✅ **Déjà existants :** {len(paires_existantes & {frozenset((a.id, b.id)) for a, b in toutes})}\n"
        f"🆕 **À créer :** {len(manquantes)}"
    )
    if sans_role:
        rapport += f"\n⚠️ **Sans rôle perso (ignorés) :** {', '.join(sans_role)}"
    if devines:
        rapport += "\n❓ **Rôle perso deviné (à vérifier) :** " + ", ".join(devines[:10])

    if simulation or not manquantes:
        titre = "🔍 SIMULATION" if simulation else "ℹ️ Rien à faire"
        await interaction.followup.send(f"{titre}\n{rapport}", ephemeral=True)
        return

    await interaction.followup.send(f"⏳ Création en cours...\n{rapport}", ephemeral=True)

    # 5. Catégorie (réutilisée si elle existe, sinon créée) + débordement à 50
    cible_cat = nettoyer_texte(nom_categorie)
    categorie = discord.utils.find(lambda c: nettoyer_texte(c.name) == cible_cat, guild.categories)
    index_cat = 1
    if not categorie:
        categorie = await guild.create_category(nom_categorie)
    nb_dans_cat = len(categorie.channels)

    role_bot = guild.me
    crees = 0
    erreurs = []

    for a, b in manquantes:
        if nb_dans_cat >= 50:
            index_cat += 1
            categorie = await guild.create_category(f"{nom_categorie} - {index_cat}")
            nb_dans_cat = 0
            await asyncio.sleep(1)

        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False, read_messages=False),
            role_bot: discord.PermissionOverwrite(view_channel=True, read_messages=True, send_messages=True),
            a: discord.PermissionOverwrite(view_channel=True, read_messages=True, send_messages=True),
            b: discord.PermissionOverwrite(view_channel=True, read_messages=True, send_messages=True),
        }
        if role_spectateurs:
            overwrites[role_spectateurs] = get_spectateur_overwrites()
        if role_orgas:
            overwrites[role_orgas] = discord.PermissionOverwrite(
                view_channel=True, read_messages=True, read_message_history=True, send_messages=True
            )

        nom = f"duo-{formater_nom_salon(a.name)}-{formater_nom_salon(b.name)}"[:100]
        try:
            await guild.create_text_channel(name=nom, category=categorie, overwrites=overwrites)
            crees += 1
            nb_dans_cat += 1
        except discord.HTTPException as e:
            erreurs.append(f"{a.name} / {b.name} : {e}")
            if e.status == 429:
                await asyncio.sleep(5)

        if crees % 20 == 0 and crees > 0:
            await interaction.followup.send(f"⏳ {crees}/{len(manquantes)} duos créés...", ephemeral=True)
        await asyncio.sleep(0.6)

    msg = f"✅ **{crees}/{len(manquantes)} duos créés** (dernière catégorie : **{categorie.name}**)."
    if erreurs:
        msg += f"\n❌ {len(erreurs)} erreur(s) :\n" + "\n".join(erreurs[:5])
    await interaction.followup.send(msg, ephemeral=True)

# ========================================================
# PENALTYS : SÉANCE DE TIRS AU BUT RAPIDE AVEC QUALIFICATION
#
# /penos action:Démarrer (orga) : tire au sort d'avance 100 plongeons du gardien (gauche / centre / droite).
# /tir direction:... (candidats) : chaque tir utilise le plongeon suivant de la liste.
#   Gardien du bon côté = penalty raté, sinon = penalty réussi.
# Un candidat qui marque 3 penaltys (réglable) est QUALIFIÉ : il passe en lecture seule dans le salon
# (son rôle perso + lui-même ne peuvent plus écrire) et ne peut plus tirer.
# /penos action:Rouvrir rend l'écriture aux qualifiés. Séance gardée en mémoire (perdue si le bot redémarre).
# ========================================================
PENO_DIRECTIONS = ["gauche", "centre", "droite"]
PENO_NB_TIRAGES = 100
PENO_BUTS_QUALIF = 3
PENO_TIR_POUR_AUTRE_ORGA_SEULEMENT = False   # True : seuls les orgas peuvent tirer pour quelqu'un d'autre
PENO_DELAI_ANIM = 0.9   # secondes entre chaque image de l'animation
PENO_EMOJI_DIR = {"gauche": "⬅️", "centre": "⬆️", "droite": "➡️"}
SESSIONS_PENO = {}      # {salon_id: {"tirages": [...], "index": int, "scores": {uid: {...}}, "qualifies": [uid, ...], ...}}
PENO_VERROUS = {}       # {salon_id: [{"cible": Role|Member, "avant": PermissionOverwrite}, ...]} pour pouvoir rouvrir


def _peno_tirer_sequence(n: int = PENO_NB_TIRAGES) -> list:
    return [random.choice(PENO_DIRECTIONS) for _ in range(n)]


def _peno_but(gardien: str = None, ballon: str = None) -> str:
    """Dessine les 3 zones du but. Sans option : gardien au centre qui attend."""
    cases = []
    for d in PENO_DIRECTIONS:
        if gardien is None:
            cases.append("🧍" if d == "centre" else "⬛")
        elif ballon is not None and d == gardien == ballon:
            cases.append("🧤⚽")
        elif d == gardien:
            cases.append("🧤")
        elif d == ballon:
            cases.append("⚽")
        else:
            cases.append("⬛")
    return "🥅  " + "   ".join(cases)


def _peno_s(n: int) -> str:
    return "s" if n > 1 else ""


def _peno_classement_texte(session: dict) -> str:
    if not session["scores"]:
        return "*Aucun tir pour l'instant.*"
    qualifies = session["qualifies"]
    # Qualifiés d'abord (dans l'ordre de qualification), puis les autres : plus de buts, moins de tirs
    ordre = sorted(
        session["scores"].items(),
        key=lambda kv: (0, qualifies.index(kv[0])) if kv[0] in qualifies else (1, -kv[1]["buts"], kv[1]["tirs"])
    )
    lignes = []
    for uid, sc in ordre:
        if uid in qualifies:
            lignes.append(f"✅ **Qualifié n°{qualifies.index(uid) + 1}** — <@{uid}> ({sc['buts']} buts sur {sc['tirs']} tirs)")
        else:
            lignes.append(f"▫️ <@{uid}> — **{sc['buts']}** but{_peno_s(sc['buts'])} sur {sc['tirs']} tir{_peno_s(sc['tirs'])}")
    return "\n".join(lignes)


async def _peno_passer_en_lecture_seule(channel, membre) -> str:
    """Retire l'écriture au joueur dans ce salon : son rôle perso (nom = pseudo) ET lui-même.
    Il garde la lecture. Renvoie '' si tout s'est bien passé, sinon un message d'avertissement."""
    cibles = []
    try:
        role_perso = _trouver_role_perso_strict(membre)
    except Exception:
        role_perso = None
    if role_perso:
        cibles.append(role_perso)
    cibles.append(membre)   # filet de sécurité : l'overwrite du membre l'emporte sur les rôles qui autoriseraient l'écriture

    erreurs = []
    for cible in cibles:
        try:
            actuel = channel.overwrites_for(cible)
            allow, deny = actuel.pair()
            avant = discord.PermissionOverwrite.from_pair(allow, deny)
            actuel.update(
                view_channel=True,
                read_message_history=True,
                send_messages=False,
                send_messages_in_threads=False,
                create_public_threads=False,
                create_private_threads=False,
                add_reactions=False,
                send_voice_messages=False,
            )
            await channel.set_permissions(cible, overwrite=actuel, reason="Penaltys : joueur qualifié (lecture seule)")
            PENO_VERROUS.setdefault(channel.id, []).append({"cible": cible, "avant": avant})
        except discord.Forbidden:
            erreurs.append("permission refusée (le bot doit pouvoir gérer les salons/rôles)")
            break
        except discord.HTTPException as e:
            erreurs.append(str(e))
    return ("⚠️ Impossible de verrouiller complètement le salon : " + " ; ".join(erreurs)) if erreurs else ""


async def _peno_rouvrir_ecriture(channel) -> int:
    """Rend l'écriture aux joueurs verrouillés (restaure leurs anciens droits). Renvoie le nombre de cibles restaurées."""
    verrous = PENO_VERROUS.pop(channel.id, [])
    n = 0
    for v in reversed(verrous):
        try:
            avant = v["avant"]
            await channel.set_permissions(v["cible"], overwrite=(None if avant.is_empty() else avant),
                                          reason="Penaltys : réouverture de l'écriture")
            n += 1
        except discord.HTTPException:
            pass
    return n


@bot.tree.command(
    name="penos",
    description="(Orga) Séance de penaltys : démarrer, classement, arrêter, ou rouvrir l'écriture des qualifiés."
)
@app_commands.describe(
    action="Que faire dans ce salon ?",
    buts_pour_qualifier="Nombre de buts pour être qualifié (par défaut 3). Utilisé au démarrage.",
    tirs_max="Nombre de tirs max par joueur (0 = illimité). Utilisé au démarrage."
)
@app_commands.choices(action=[
    app_commands.Choice(name="▶️ Démarrer (tire 100 plongeons au sort)", value="demarrer"),
    app_commands.Choice(name="📊 Classement", value="classement"),
    app_commands.Choice(name="🛑 Arrêter (classement final)", value="arreter"),
    app_commands.Choice(name="🔓 Rouvrir l'écriture des qualifiés", value="rouvrir"),
])
@app_commands.check(est_orga_ou_admin)
async def penos(
    interaction: discord.Interaction,
    action: app_commands.Choice[str],
    buts_pour_qualifier: app_commands.Range[int, 1, 20] = PENO_BUTS_QUALIF,
    tirs_max: app_commands.Range[int, 0, 50] = 0
):
    cid = interaction.channel_id
    session = SESSIONS_PENO.get(cid)
    act = action.value if isinstance(action, app_commands.Choice) else action

    if act == "rouvrir":
        if not PENO_VERROUS.get(cid):
            await interaction.response.send_message("ℹ️ Aucun joueur verrouillé dans ce salon.", ephemeral=True)
            return
        await interaction.response.defer()
        n = await _peno_rouvrir_ecriture(interaction.channel)
        await interaction.followup.send(f"🔓 L'écriture est rouverte pour les qualifiés ({n} accès restauré{_peno_s(n)}).")
        return

    if act == "demarrer":
        if session:
            await interaction.response.send_message(
                "⚠️ Une séance est déjà en cours ici. Arrête-la d'abord avec `/penos action:Arrêter`.", ephemeral=True)
            return
        SESSIONS_PENO[cid] = {
            "tirages": _peno_tirer_sequence(),
            "index": 0,
            "buts_qualif": buts_pour_qualifier,
            "tirs_max": tirs_max,
            "scores": {},
            "qualifies": [],
            "en_cours": set()
        }
        limite = f"\n🎯 **{tirs_max} tir{_peno_s(tirs_max)}** maximum par joueur." if tirs_max else ""
        embed = discord.Embed(
            title="⚽ SÉANCE DE PENALTYS",
            description=(
                "Le gardien est prêt, ses plongeons sont tirés au sort !\n\n"
                "▶️ Tape `/tir` et choisis ta direction : **gauche**, **centre** ou **droite**.\n"
                "🧤 Si le gardien plonge du bon côté, le penalty est raté.\n\n"
                f"🏆 **Marque {buts_pour_qualifier} penalty{'s' if buts_pour_qualifier > 1 else ''} pour te qualifier !** "
                "Dès que c'est fait, ton accès à ce salon passe en **lecture seule**."
                f"{limite}"
            ),
            color=discord.Color.gold()
        )
        await interaction.response.send_message(embed=embed)
        return

    if not session:
        await interaction.response.send_message("❌ Aucune séance de penaltys en cours ici.", ephemeral=True)
        return

    if act == "classement":
        embed = discord.Embed(title="📊 CLASSEMENT PENALTYS", description=_peno_classement_texte(session), color=discord.Color.blue())
        await interaction.response.send_message(embed=embed)
        return

    # arrêter
    del SESSIONS_PENO[cid]
    pied = ""
    if PENO_VERROUS.get(cid):
        pied = "\n\n🔒 Les qualifiés restent en lecture seule. `/penos action:Rouvrir` leur rend l'écriture."
    embed = discord.Embed(title="🏁 FIN DE LA SÉANCE — CLASSEMENT FINAL",
                          description=_peno_classement_texte(session) + pied, color=discord.Color.red())
    await interaction.response.send_message(embed=embed)


@bot.tree.command(name="tir", description="Tire un penalty ! Choisis ta direction.")
@app_commands.describe(
    direction="Où tires-tu ?",
    pour="(Optionnel) Tirer pour quelqu'un d'autre : le tir et le score comptent pour lui"
)
@app_commands.choices(direction=[
    app_commands.Choice(name="⬅️ Gauche", value="gauche"),
    app_commands.Choice(name="⬆️ Centre", value="centre"),
    app_commands.Choice(name="➡️ Droite", value="droite"),
])
async def tir(interaction: discord.Interaction, direction: app_commands.Choice[str], pour: discord.Member = None):
    cid = interaction.channel_id
    session = SESSIONS_PENO.get(cid)
    if not session:
        await interaction.response.send_message("❌ Pas de séance de penaltys en cours ici.", ephemeral=True)
        return

    tireur = interaction.user
    cible = pour or tireur            # le joueur pour qui le tir compte
    pour_soi = (cible.id == tireur.id)
    if not pour_soi:
        if cible.bot:
            await interaction.response.send_message("❌ Tu ne peux pas tirer pour un bot.", ephemeral=True)
            return
        if PENO_TIR_POUR_AUTRE_ORGA_SEULEMENT and not est_orga_ou_admin(interaction):
            await interaction.response.send_message("⛔ Seuls les orgas peuvent tirer pour quelqu'un d'autre.", ephemeral=True)
            return

    uid = cible.id
    if uid in session["qualifies"]:
        qui = "Tu es déjà **qualifié**" if pour_soi else f"**{cible.display_name}** est déjà **qualifié**"
        await interaction.response.send_message(f"✅ {qui}, plus besoin de tirer !", ephemeral=True)
        return
    if uid in session["en_cours"]:
        qui = "Ton tir est" if pour_soi else f"Le tir de **{cible.display_name}** est"
        await interaction.response.send_message(f"⏳ {qui} encore en cours !", ephemeral=True)
        return

    sc = session["scores"].setdefault(uid, {"buts": 0, "tirs": 0})
    if session["tirs_max"] and sc["tirs"] >= session["tirs_max"]:
        await interaction.response.send_message(f"🛑 Tu as utilisé tes **{session['tirs_max']} tirs**.", ephemeral=True)
        return

    dir_tir = direction.value if isinstance(direction, app_commands.Choice) else direction

    # Plongeon suivant de la liste (on en retire une nouvelle fournée si les 100 sont épuisés)
    if session["index"] >= len(session["tirages"]):
        session["tirages"] += _peno_tirer_sequence()
    dir_gardien = session["tirages"][session["index"]]
    session["index"] += 1

    but = (dir_gardien != dir_tir)
    sc["tirs"] += 1
    qualifie_maintenant = False
    if but:
        sc["buts"] += 1
        if sc["buts"] >= session["buts_qualif"]:
            session["qualifies"].append(uid)     # le rang de qualification est fixé ici, dans l'ordre des tirs
            qualifie_maintenant = True
    session["en_cours"].add(uid)
    nom = cible.display_name
    texte_tireur = f"**{nom}**" if pour_soi else f"**{tireur.display_name}** (pour **{nom}**)"
    objectif = session["buts_qualif"]

    try:
        # Image 1 : le tireur s'élance, le gardien attend au centre
        await interaction.response.send_message(embed=discord.Embed(
            description=f"⚽ {texte_tireur} pose le ballon et tire à **{dir_tir}** {PENO_EMOJI_DIR[dir_tir]} ...\n\n{_peno_but()}",
            color=discord.Color.blue()
        ))
        await asyncio.sleep(PENO_DELAI_ANIM)

        # Image 2 : plongeon du gardien
        try:
            await interaction.edit_original_response(embed=discord.Embed(
                description=f"⚽ {texte_tireur} tire à **{dir_tir}** {PENO_EMOJI_DIR[dir_tir]}\n🧤 **Le gardien plonge à {dir_gardien}** {PENO_EMOJI_DIR[dir_gardien]} !\n\n{_peno_but(dir_gardien)}",
                color=discord.Color.blue()
            ))
        except discord.HTTPException:
            pass
        await asyncio.sleep(PENO_DELAI_ANIM)

        # Image 3 : résultat
        if but:
            titre, couleur = "⚽ **BUT !** Penalty réussi 🎉", discord.Color.green()
        else:
            titre, couleur = "🧤 **ARRÊTÉ !** Penalty raté ❌", discord.Color.red()
        try:
            await interaction.edit_original_response(embed=discord.Embed(
                description=(
                    f"⚽ {texte_tireur} tire à **{dir_tir}** {PENO_EMOJI_DIR[dir_tir]}\n"
                    f"🧤 Le gardien a plongé à **{dir_gardien}** {PENO_EMOJI_DIR[dir_gardien]}\n\n"
                    f"{_peno_but(dir_gardien, dir_tir)}\n\n{titre}\n"
                    f"📊 {nom} : **{sc['buts']}/{objectif}** but{_peno_s(sc['buts'])} pour se qualifier ({sc['tirs']} tir{_peno_s(sc['tirs'])})"
                ),
                color=couleur
            ))
        except discord.HTTPException:
            pass
    finally:
        session["en_cours"].discard(uid)

    # Qualification : lecture seule dans ce salon + annonce (après l'animation, pour ne pas la gâcher)
    if qualifie_maintenant:
        rang = session["qualifies"].index(uid) + 1
        alerte = ""
        try:
            alerte = await _peno_passer_en_lecture_seule(interaction.channel, cible)
        except Exception as e:
            alerte = f"⚠️ Impossible de verrouiller le salon : {e}"
        try:
            await interaction.channel.send(embed=discord.Embed(
                title=f"🏆 {nom} EST QUALIFIÉ !",
                description=(
                    f"{cible.mention} a marqué **{objectif} penalty{'s' if objectif > 1 else ''}** "
                    f"en {sc['tirs']} tir{_peno_s(sc['tirs'])} : **qualifié n°{rang}** !\n"
                    "🔒 Son accès à ce salon passe en **lecture seule**."
                    + (f"\n\n{alerte}" if alerte else "")
                ),
                color=discord.Color.gold()
            ))
        except discord.HTTPException:
            pass


# ========================================================
# ÉPREUVE CONNEXION : trouver le lien entre des images (10 énigmes de 5 images)
#
# Images : C<énigme>-<numéro>.<extension>   ex : C1-1.webp, C1-2.png, ... C10-5.jpg
# (n'importe quel format courant ; placées à côté de bot.py ou dans un sous-dossier du projet)
#
# /connexion action:Démarrer candidat:@X (orga, dans le salon du candidat) : poste les règles avec un bouton
# "Lancer l'épreuve" (seul le candidat peut le presser, c'est là que le chrono démarre).
# Sous chaque image : « Next » et « Donner ma réponse ».
#  - 30 s par image ; sans action, l'image suivante arrive toute seule.
#  - Le temps non utilisé s'ajoute à l'image suivante (Next à 10 s = 20 s gagnées -> 30 + 20 = 50 s),
#    cumulé image après image mais remis à zéro à chaque nouvelle énigme.
#  - « Donner ma réponse » : 10 s pour écrire (le chrono de l'image est en pause). Rien d'écrit = image
#    suivante directement (comme un Next). UNE SEULE réponse par énigme : elle est définitive.
# L'état est sauvegardé dans connexion_sessions.json : si le bot redémarre, l'épreuve reprend où elle en était.
# Chaque réponse est envoyée aux logs orgas dès qu'elle est donnée ; récapitulatif final (salon + logs orgas) ;
# historique permanent dans connexion_resultats.json ; /connexion action:Voir les réponses pour les consulter.
# Points si la réponse est bonne : 10 (image 1), 7, 5, 3, 1 (image 5).
# ========================================================
CONNEXION_NB_ENIGMES = 10
CONNEXION_NB_IMAGES = 5
CONNEXION_SEC_PAR_IMAGE = 30
CONNEXION_BONUS_AVANTAGE = 10         # avantage « indice en 4e » : +10 s par image
CONNEXION_SEC_PAR_IMAGE_MALUS = 20   # malus « temps réduit » : 20 s par image au lieu de 30
CONNEXION_SEC_SAISIE = 10       # temps pour écrire la réponse après avoir cliqué sur « Donner ma réponse »
CONNEXION_GRACE_SAISIE = 1.5    # tolérance (latence Discord) sur l'envoi de la réponse, non affichée
CONNEXION_MIN_REPRISE = 15      # après un redémarrage : temps minimum laissé sur l'image en cours
CONNEXION_MARGE_ENVOI = 1.0     # secondes ajoutées au chrono pour laisser le temps à l'image de s'afficher
CONNEXION_FICHIER = "connexion_sessions.json"          # état des épreuves EN COURS (vidé à la fin)
CONNEXION_ARCHIVE = "connexion_resultats.json"         # historique permanent des réponses (jamais vidé)
CONNEXION_POINTS = {1: 10, 2: 7, 3: 5, 4: 3, 5: 1}     # points si la réponse est bonne, selon l'image où elle est donnée
CONNEXION_EXTENSIONS = (".png", ".jpg", ".jpeg", ".jfif", ".webp", ".gif", ".bmp", ".avif")
CONNEXION_MOTIF = re.compile(r"^c(\d+)-(\d+)\.([a-z0-9]+)$", re.IGNORECASE)
SESSIONS_CONNEXION = {}         # {salon_id: session}
_CONNEXION_TACHES_FOND = set()  # garde une référence aux tâches lancées en arrière-plan
_CONNEXION_REPRIS = False

_CX_CHAMPS_SAUVEGARDE = (
    "salon", "uid", "etat", "enigme", "image", "budget", "deadline_nominal", "gain", "acc",
    "phase", "restant_au_clic", "fenetre_fin", "propose", "msg_id", "resultats", "reponse_en_attente", "malus", "sec_image", "inverse_45",
)


def connexion_indexer_images() -> dict:
    """Cherche les fichiers C<x>-<y>.<ext> dans le dossier du bot et ses sous-dossiers (3 niveaux max).
    Renvoie {(x, y): chemin}."""
    racines = []
    for d in _destination_dossiers():
        d = os.path.realpath(d)
        if d not in racines:
            racines.append(d)
    index = {}
    for racine in racines:
        for dossier, sous_dossiers, fichiers in os.walk(racine):
            sous_dossiers[:] = sorted(sd for sd in sous_dossiers
                                      if not sd.startswith(".") and sd not in ("node_modules", "__pycache__", "fonts"))
            if os.path.relpath(dossier, racine).count(os.sep) >= 2:
                sous_dossiers[:] = []
            for f in sorted(fichiers):
                m = CONNEXION_MOTIF.match(f)
                if not m or ("." + m.group(3).lower()) not in CONNEXION_EXTENSIONS:
                    continue
                cle = (int(m.group(1)), int(m.group(2)))
                if 1 <= cle[0] <= CONNEXION_NB_ENIGMES and 1 <= cle[1] <= CONNEXION_NB_IMAGES:
                    index.setdefault(cle, os.path.join(dossier, f))
    return index


def _cx_duree(sec: float) -> str:
    sec = int(round(sec))
    m, s = divmod(sec, 60)
    return f"{m} min {s:02d} s" if m else f"{s} s"


def _cx_arriere_plan(coro):
    t = asyncio.create_task(coro)
    _CONNEXION_TACHES_FOND.add(t)
    t.add_done_callback(_CONNEXION_TACHES_FOND.discard)


async def _cx_retirer_boutons(msg):
    try:
        await msg.edit(view=None)
    except Exception:
        pass


def _cx_points(image) -> int:
    return CONNEXION_POINTS.get(image or 0, 0)


def _cx_points_texte() -> str:
    morceaux = []
    for k in sorted(CONNEXION_POINTS):
        v = CONNEXION_POINTS[k]
        morceaux.append(f"**{k}{'re' if k == 1 else 'e'} image : {v} pt{'s' if v > 1 else ''}**")
    return " · ".join(morceaux)


def connexion_archiver(s: dict, interrompue: bool):
    """Ajoute l'épreuve (réponses, temps) à l'historique permanent connexion_resultats.json."""
    try:
        try:
            with open(CONNEXION_ARCHIVE, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (FileNotFoundError, ValueError):
            data = []
        data.append({
            "date": datetime.datetime.now().isoformat(timespec="seconds"),
            "salon": s["salon"], "salon_nom": getattr(s.get("channel"), "name", None),
            "uid": s["uid"], "interrompue": bool(interrompue), "resultats": s["resultats"],
        })
        tmp = CONNEXION_ARCHIVE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, CONNEXION_ARCHIVE)
    except Exception as e:
        print(f"⚠️ Archivage Connexion impossible : {e}")


async def _cx_log_reponse(s: dict, x: int, y: int, texte: str, recuperee: bool = False):
    """Envoie la réponse aux logs orgas tout de suite (sans attendre la fin de l'épreuve)."""
    try:
        salon_logs = bot.get_channel(CHAN_LOGS_ORGA_ID)
        if not salon_logs:
            print("⚠️ Salon des logs orgas introuvable : réponse Connexion non envoyée en direct.")
            return
        rep_txt = discord.utils.escape_markdown(str(texte))[:300]
        pts = _cx_points(y)
        await salon_logs.send(embed=discord.Embed(
            title=f"💡 Connexion — énigme {x}/{CONNEXION_NB_ENIGMES}" + (" (récupérée après redémarrage)" if recuperee else ""),
            description=(f"👤 <@{s['uid']}> · #{getattr(s['channel'], 'name', s['salon'])}\n"
                         f"« {rep_txt} »\n"
                         f"📍 Donnée à l'**image {y}/{CONNEXION_NB_IMAGES}** → **{pts} pt{'s' if pts > 1 else ''}** si la réponse est bonne"),
            color=discord.Color.blue()))
    except Exception as e:
        print(f"⚠️ Log orga Connexion impossible : {e}")


# ---------------------------------------------------------------- sauvegarde / reprise
def connexion_sauvegarder():
    """Écrit l'état de toutes les épreuves en cours dans connexion_sessions.json (écriture atomique)."""
    try:
        data = {str(cid): {k: s.get(k) for k in _CX_CHAMPS_SAUVEGARDE}
                for cid, s in SESSIONS_CONNEXION.items() if s["etat"] in ("attente", "en_cours")}
        tmp = CONNEXION_FICHIER + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, CONNEXION_FICHIER)
    except Exception as e:
        print(f"⚠️ Sauvegarde Connexion impossible : {e}")


CONNEXION_IMAGES_FLOUTEES = (1, 3)   # le flou ne touche que les images 1 et 3 de chaque énigme
CONNEXION_FLOU_DIVISEUR = 110        # rayon du flou = plus grand côté / ce nombre (plus grand = moins flou)


def _cx_appliquer_malus(chemin: str, malus: str, y: int = 0):
    """Renvoie (octets, nom_de_fichier) de l'image avec le malus (noir et blanc / flou). None si impossible."""
    try:
        with Image.open(chemin) as im:
            im.load()
            if getattr(im, "is_animated", False):
                im.seek(0)
            img = im.convert("RGBA")
        fond = Image.new("RGB", img.size, (255, 255, 255))
        fond.paste(img, mask=img.split()[3])
        img = fond
        if malus in ("nb", "nb_flou"):
            img = img.convert("L").convert("RGB")
        if malus in ("flou", "nb_flou") and y in CONNEXION_IMAGES_FLOUTEES:
            img = img.filter(ImageFilter.GaussianBlur(radius=max(2, max(img.size) / CONNEXION_FLOU_DIVISEUR)))
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=88)
        return buf.getvalue(), "image.jpg"
    except Exception as e:
        print(f"⚠️ Malus Connexion non appliqué ({chemin}) : {e}")
        return None


def _cx_nouvelle_session(cid, channel, uid, images) -> dict:
    return {
        "salon": cid, "channel": channel, "uid": uid, "images": images,
        "etat": "attente", "cur": None, "task": None, "events": asyncio.Queue(), "resultats": [],
        "enigme": 0, "image": None, "propose": False, "phase": "image",
        "budget": 0.0, "deadline": 0.0, "deadline_nominal": 0.0, "gain": 0.0, "acc": 0.0,
        "restant_au_clic": 0.0, "fenetre_fin": 0.0, "msg_id": None, "reponse_en_attente": None,
        # point de départ du déroulement (modifié lors d'une reprise après redémarrage)
        "x_depart": 1, "y_depart": 1, "gain_depart": 0.0, "budget_depart": None,
        "sec_image": None,   # durée par image ; None = normale (30 s), 20 s si malus « temps réduit »
        "inverse_45": False,   # avantage : l'image 5 (indice) arrive en 4e position, l'image 4 en 5e
        "malus": "aucun",   # aucun | nb | flou | nb_flou (appliqué aux images envoyées au candidat)
    }


async def connexion_reprendre(bot_):
    """À appeler au démarrage du bot : relance les épreuves Connexion interrompues par un redémarrage."""
    global _CONNEXION_REPRIS
    if _CONNEXION_REPRIS:
        return
    _CONNEXION_REPRIS = True
    if not os.path.exists(CONNEXION_FICHIER):
        return
    try:
        with open(CONNEXION_FICHIER, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        print(f"⚠️ Lecture de la sauvegarde Connexion impossible : {e}")
        return
    if not data:
        return
    images = await asyncio.to_thread(connexion_indexer_images)
    for cid_str, d in data.items():
        cid = int(cid_str)
        channel = bot_.get_channel(cid)
        if cid in SESSIONS_CONNEXION or channel is None:
            print(f"⚠️ Reprise Connexion ignorée pour le salon {cid} (salon introuvable ou épreuve déjà active).")
            continue
        s = _cx_nouvelle_session(cid, channel, d["uid"], images)
        s.update({k: d[k] for k in _CX_CHAMPS_SAUVEGARDE if k in d and k not in ("salon", "uid")})
        SESSIONS_CONNEXION[cid] = s
        try:
            await _cx_reprendre_session(s)
        except Exception as e:
            print(f"❌ Reprise Connexion impossible pour le salon {cid} : {e}")


async def _cx_reprendre_session(s: dict):
    channel = s["channel"]
    # Les boutons de l'ancien message ne marchent plus : on les retire (au mieux)
    if s.get("msg_id"):
        try:
            ancien = await channel.fetch_message(s["msg_id"])
            await ancien.edit(view=None)
        except Exception:
            pass

    if s["etat"] == "attente":
        msg = await channel.send(
            content=f"<@{s['uid']}>",
            embed=discord.Embed(
                title="🔄 LE BOT A REDÉMARRÉ",
                description="Les règles sont juste au-dessus. Clique sur le bouton pour lancer l'épreuve.",
                color=discord.Color.orange()),
            view=ConnexionDemarrerVue(s))
        s["msg_id"] = msg.id
        connexion_sauvegarder()
        return

    # Épreuve en cours : on retrouve la position
    if s.get("reponse_en_attente") and len(s["resultats"]) < s["enigme"]:
        s["resultats"].append({"enigme": s["enigme"], "statut": "propose", "proposition": s["reponse_en_attente"],
                               "image": s["image"] or 1, "temps": s["acc"]})
        _cx_arriere_plan(_cx_log_reponse(s, s["enigme"], s["image"] or 1, s["reponse_en_attente"], recuperee=True))
    s["reponse_en_attente"] = None
    if len(s["resultats"]) >= s["enigme"]:
        # l'énigme sauvegardée était déjà terminée : on repart sur la suivante
        x = len(s["resultats"]) + 1
        s.update(x_depart=x, y_depart=1, gain_depart=0.0, budget_depart=None, acc=0.0)
        infos = f"énigme **{x}/{CONNEXION_NB_ENIGMES}**" if x <= CONNEXION_NB_ENIGMES else "fin de l'épreuve"
    else:
        y = s["image"] or 1
        if s["phase"] == "saisie":
            restant = s["restant_au_clic"]                  # la fenêtre de saisie est perdue : on rend le temps de l'image
        else:
            restant = s["deadline_nominal"] - time.time()
        restant = max(float(CONNEXION_MIN_REPRISE), restant)
        s.update(x_depart=s["enigme"], y_depart=y, gain_depart=0.0, budget_depart=restant)
        infos = f"énigme **{s['enigme']}/{CONNEXION_NB_ENIGMES}**, image **{y}/{CONNEXION_NB_IMAGES}** ({int(restant)} s)"
    s.update(propose=False, phase="image", cur=None)
    await channel.send(f"🔄 **Le bot a redémarré.** L'épreuve Connexion reprend : {infos}. "
                       "Tes réponses déjà données sont conservées.")
    s["task"] = asyncio.create_task(_cx_runner(s))


# ---------------------------------------------------------------- règles
def connexion_regles_embed(candidat, sec: int = None, inverse_45: bool = False) -> "discord.Embed":
    sec = int(sec or CONNEXION_SEC_PAR_IMAGE)
    n, n1 = CONNEXION_NB_IMAGES, CONNEXION_NB_IMAGES - 1
    ex_next = 10
    ex_total = sec + (sec - ex_next)
    pts_max = CONNEXION_NB_ENIGMES * max(CONNEXION_POINTS.values())
    return discord.Embed(
        title="🧩 ÉPREUVE CONNEXION — LES RÈGLES",
        description=(
            f"{candidat.mention}, lis bien les règles avant de te lancer.\n\n"
            f"**🎯 But :** pour chaque énigme, tu découvres **{CONNEXION_NB_IMAGES} images**. "
            f"Les **{CONNEXION_NB_IMAGES - 1} premières** ont un point commun : trouve le **lien** entre elles !\n"
            + (
                f"💡 La **{n}e et dernière image est un indice** : elle donne une indication sur le lien entre les {n1} premières.\n"
                if not inverse_45 else
                f"💡 Une des images est un **indice** : elle donne une indication sur le lien entre les {n1} autres.\n"
                f"🎁 **Avantage :** l'**indice t'est donné en {n1}e position** (au lieu de la {n}e), "
                f"et la {n}e et dernière image est l'une des {n1} images du lien. "
                f"De plus, tu gagnes **+{CONNEXION_BONUS_AVANTAGE} secondes par image**.\n"
            ) +
            "✍️ **La réponse est une phrase** (pas un simple mot) : écris le lien sous forme de phrase.\n\n"
            "**📋 Déroulement**\n"
            f"1️⃣ Il y a **{CONNEXION_NB_ENIGMES} énigmes**. Pour chacune, les images arrivent **une par une** "
            f"(jusqu'à {CONNEXION_NB_IMAGES}).\n"
            "2️⃣ Sous chaque image, deux boutons :\n"
            "　⏭️ **Next** : passer à l'image suivante\n"
            "　💡 **Donner ma réponse** : proposer le lien que tu as trouvé\n"
            f"3️⃣ Après **Donner ma réponse**, une fenêtre s'ouvre : tu as **{CONNEXION_SEC_SAISIE} secondes** pour écrire ta réponse. "
            "Le chrono de l'image est mis en pause pendant ce temps. "
            "**Si tu n'écris rien dans les temps, tu passes directement à l'image suivante** (comme un Next : "
            "le temps qui te restait est conservé).\n"
            "4️⃣ **Une seule réponse possible par énigme.** Dès qu'elle est envoyée, elle est **définitive** et l'énigme suivante démarre aussitôt. "
            "(Une fenêtre laissée vide ne compte pas comme réponse.)\n"
            f"5️⃣ Sans réponse, l'énigme se termine après la {CONNEXION_NB_IMAGES}e image.\n\n"
            "**🏆 Points** (uniquement si ta réponse est bonne)\n"
            f"• {_cx_points_texte()}\n"
            "• Ce qui compte, c'est l'image sur laquelle tu cliques sur **Donner ma réponse** : plus tu devines tôt, plus tu marques !\n"
            f"• Mauvaise réponse ou pas de réponse : **0 pt**. Maximum : **{pts_max} points**.\n\n"
            "**⏱️ Chrono**\n"
            f"• Tu as **{sec} secondes par image**. Au bout de {sec} s, l'image suivante arrive **automatiquement**.\n"
            f"• **Next = temps gagné** : le temps non utilisé s'ajoute à l'image suivante. "
            f"Exemple : Next après {ex_next} s → {sec - ex_next} s gagnées → **{sec} + {sec - ex_next} = {ex_total} s** pour l'image suivante.\n"
            "• Ce temps gagné **se cumule** d'image en image, mais repart à **zéro à chaque nouvelle énigme**.\n"
            f"• Après la {CONNEXION_NB_IMAGES}e image (Next ou fin du chrono), l'énigme est terminée.\n\n"
            "**⚠️ À savoir**\n"
            "• Seul le candidat peut utiliser les boutons.\n"
            "• Le chrono de la 1re image démarre dès que tu cliques sur **Lancer l'épreuve**.\n"
            f"• Si le bot redémarre, l'épreuve **reprend où tu en étais** (au moins {CONNEXION_MIN_REPRISE} s sur l'image en cours)."
        ),
        color=discord.Color.gold()
    )


# ---------------------------------------------------------------- boutons et fenêtre de réponse
class ConnexionDemarrerVue(discord.ui.View):
    def __init__(self, session: dict):
        super().__init__(timeout=None)
        self.session = session

    @discord.ui.button(label="Lancer l'épreuve", style=discord.ButtonStyle.success, emoji="▶️")
    async def lancer(self, interaction: discord.Interaction, button):
        s = self.session
        if SESSIONS_CONNEXION.get(s["salon"]) is not s or s["etat"] == "arrete":
            await interaction.response.send_message("🛑 Cette épreuve a été annulée.", ephemeral=True)
            return
        if interaction.user.id != s["uid"]:
            await interaction.response.send_message("⛔ Ce bouton est réservé au candidat.", ephemeral=True)
            return
        if s["etat"] != "attente":
            await interaction.response.send_message("⚠️ L'épreuve est déjà lancée.", ephemeral=True)
            return
        s["etat"] = "en_cours"
        connexion_sauvegarder()
        await interaction.response.edit_message(view=None)
        s["task"] = asyncio.create_task(_cx_runner(s))


class ConnexionModal(discord.ui.Modal):
    def __init__(self, session: dict, tag: tuple):
        super().__init__(title=f"Énigme {tag[0]} — {CONNEXION_SEC_SAISIE} s pour écrire !")
        self.session = session
        self.tag = tag
        self.solution = discord.ui.TextInput(
            label=f"Ta réponse ({CONNEXION_SEC_SAISIE} secondes !)",
            style=discord.TextStyle.short,
            max_length=200,
            required=True
        )
        self.add_item(self.solution)

    async def on_submit(self, interaction: discord.Interaction):
        s = self.session
        texte = str(self.solution.value).strip()
        if (interaction.user.id != s["uid"] or s["etat"] != "en_cours" or s["propose"]
                or s["phase"] != "saisie" or s["cur"] != self.tag or time.time() > s["fenetre_fin"]):
            await interaction.response.send_message(
                f"⌛ Trop tard : tes {CONNEXION_SEC_SAISIE} secondes sont écoulées (ou l'énigme est terminée). "
                "Ta réponse n'est pas prise en compte.", ephemeral=True)
            return
        if not texte:
            await interaction.response.send_message("❌ Ta réponse est vide. Tu peux encore écrire, si tu es dans les temps.", ephemeral=True)
            return
        s["propose"] = True   # une seule réponse par énigme
        s["reponse_en_attente"] = texte
        connexion_sauvegarder()
        s["events"].put_nowait(("soumis", self.tag, time.time(), texte))
        await interaction.response.send_message("✅ Réponse enregistrée !", ephemeral=True)


class ConnexionImageVue(discord.ui.View):
    def __init__(self, session: dict, tag: tuple, derniere: bool):
        super().__init__(timeout=None)
        self.session = session
        self.tag = tag
        if derniere:
            self.next_btn.label = "Passer l'énigme"

    async def _verifier(self, interaction: discord.Interaction) -> bool:
        s = self.session
        if interaction.user.id != s["uid"]:
            await interaction.response.send_message("⛔ Ces boutons sont réservés au candidat.", ephemeral=True)
            return False
        if s["etat"] != "en_cours" or s["cur"] != self.tag:
            await interaction.response.send_message("⌛ Cette image n'est plus active.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Next", style=discord.ButtonStyle.primary, emoji="⏭️")
    async def next_btn(self, interaction: discord.Interaction, button):
        if not await self._verifier(interaction):
            return
        if self.session["phase"] != "image":
            await interaction.response.send_message("✍️ Tu es en train de répondre : écris ta réponse dans la fenêtre.", ephemeral=True)
            return
        self.session["events"].put_nowait(("next", self.tag, time.time()))
        await interaction.response.defer()

    @discord.ui.button(label="Donner ma réponse", style=discord.ButtonStyle.success, emoji="💡")
    async def repondre_btn(self, interaction: discord.Interaction, button):
        s = self.session
        if not await self._verifier(interaction):
            return
        if s["propose"]:
            await interaction.response.send_message("⚠️ Tu as déjà répondu à cette énigme (une seule réponse possible).", ephemeral=True)
            return
        if s["phase"] == "saisie":                  # fenêtre déjà ouverte : on rouvre simplement la fenêtre d'écriture
            if time.time() <= s["fenetre_fin"]:
                await interaction.response.send_modal(ConnexionModal(s, self.tag))
            else:
                await interaction.response.send_message("⌛ Trop tard, les secondes sont écoulées.", ephemeral=True)
            return
        t = time.time()
        s["phase"] = "saisie"
        s["fenetre_fin"] = t + CONNEXION_SEC_SAISIE + CONNEXION_GRACE_SAISIE
        s["restant_au_clic"] = max(0.0, s["deadline_nominal"] - t)
        s["events"].put_nowait(("repondre", self.tag, t))
        connexion_sauvegarder()
        await interaction.response.send_modal(ConnexionModal(s, self.tag))


# ---------------------------------------------------------------- déroulement
async def _cx_envoyer_image(s: dict, x: int, y: int, budget: float, gain: float, note: str = None):
    channel = s["channel"]
    s["deadline_nominal"] = time.time() + budget
    s["deadline"] = s["deadline_nominal"] + CONNEXION_MARGE_ENVOI
    s["budget"], s["gain"], s["image"], s["phase"], s["cur"] = budget, gain, y, "image", (x, y)

    desc = f"⏱️ Fin du chrono <t:{int(s['deadline'])}:R>\n*({int(round(budget))} s pour cette image"
    if gain >= 1:
        desc += f", dont **{int(round(gain))} s gagnées**"
    desc += ")*"
    if note:
        desc = f"{note}\n{desc}"
    embed = discord.Embed(title=f"🧩 ÉNIGME {x}/{CONNEXION_NB_ENIGMES} — IMAGE {y}/{CONNEXION_NB_IMAGES}",
                          description=desc, color=discord.Color.blue())
    embed.set_footer(text=f"Next = image suivante • Donner ma réponse = {CONNEXION_SEC_SAISIE} s pour écrire (une seule réponse par énigme)")
    vue = ConnexionImageVue(s, (x, y), derniere=(y == CONNEXION_NB_IMAGES))

    y_fichier = {CONNEXION_NB_IMAGES - 1: CONNEXION_NB_IMAGES, CONNEXION_NB_IMAGES: CONNEXION_NB_IMAGES - 1}.get(y, y) if s.get("inverse_45") else y
    chemin = s["images"].get((x, y_fichier))
    if chemin and os.path.exists(chemin):
        nom = os.path.basename(chemin)
        modif = None
        if s.get("malus", "aucun") != "aucun":
            modif = await asyncio.to_thread(_cx_appliquer_malus, chemin, s["malus"], y)
        if modif:
            octets, nom = modif
            fichier = discord.File(io.BytesIO(octets), filename=nom)
        else:
            fichier = discord.File(chemin, filename=nom)
        embed.set_image(url=f"attachment://{nom}")
        msg = await channel.send(embed=embed, file=fichier, view=vue)
    else:
        embed.description += f"\n⚠️ *Image C{x}-{y} introuvable.*"
        msg = await channel.send(embed=embed, view=vue)
    s["msg_id"] = getattr(msg, "id", None)
    connexion_sauvegarder()
    return msg


async def _cx_attendre(s: dict, accepte, deadline: float):
    """Attend un évènement accepté par `accepte`, jusqu'à `deadline`. Renvoie None si le temps est écoulé.
    Les évènements périmés sont ignorés ; un évènement arrivé juste avant l'échéance est toujours traité."""
    while True:
        restant = deadline - time.time()
        try:
            if restant <= 0:
                evt = s["events"].get_nowait()
            else:
                evt = await asyncio.wait_for(s["events"].get(), timeout=restant)
        except asyncio.TimeoutError:
            continue                      # on revérifie la file une dernière fois
        except asyncio.QueueEmpty:
            return None
        if accepte(evt):
            return evt


def connexion_recap_embed(s: dict, interrompue: bool) -> "discord.Embed":
    lignes = []
    total = 0.0
    points_possibles = 0
    for r in s["resultats"]:
        total += r["temps"]
        if r["statut"] == "propose":
            rep = discord.utils.escape_markdown(str(r["proposition"]))[:150]
            pts = _cx_points(r["image"])
            points_possibles += pts
            txt = f"💡 « {rep} » *(image {r['image']}/{CONNEXION_NB_IMAGES} · {pts} pt{'s' if pts > 1 else ''} si bonne)*"
        elif r["statut"] == "passee":
            txt = "⏭️ Passée, sans réponse"
        else:
            txt = "⌛ Temps écoulé, sans réponse"
        lignes.append(f"**{r['enigme']}.** {txt} · ⏱️ {_cx_duree(r['temps'])}")
    for n in range(len(s["resultats"]) + 1, CONNEXION_NB_ENIGMES + 1):
        lignes.append(f"**{n}.** ⏸️ *Non jouée*")
    titre = "🧩 RÉCAPITULATIF — ÉPREUVE CONNEXION" + (" (INTERROMPUE)" if interrompue else "")
    return discord.Embed(
        title=titre,
        description=(f"👤 Candidat : <@{s['uid']}>\n\n" + "\n".join(lignes)
                     + f"\n\n🏆 **Points si toutes les réponses données sont bonnes : {points_possibles}**"
                     + f"\n⏱️ **Temps total de jeu : {_cx_duree(total)}**")[:4000],
        color=discord.Color.red() if interrompue else discord.Color.gold()
    )


async def _cx_envoyer_recap(s: dict, interrompue: bool):
    connexion_archiver(s, interrompue)
    embed = connexion_recap_embed(s, interrompue)
    try:
        await s["channel"].send(embed=embed)
    except Exception as e:
        print(f"❌ Récap Connexion non envoyé dans le salon : {e}")
    try:
        salon_logs = bot.get_channel(CHAN_LOGS_ORGA_ID)
        if salon_logs:
            copie = connexion_recap_embed(s, interrompue)
            copie.set_footer(text=f"Salon : #{getattr(s['channel'], 'name', s['salon'])}")
            await salon_logs.send(embed=copie)
    except Exception as e:
        print(f"❌ Récap Connexion non envoyé aux logs orgas : {e}")


async def _cx_runner(s: dict):
    channel = s["channel"]
    interrompue = False
    x0, y0, gain0, budget0 = s["x_depart"], s["y_depart"], s["gain_depart"], s["budget_depart"]
    try:
        for x in range(x0, CONNEXION_NB_ENIGMES + 1):
            s["enigme"], s["propose"], s["phase"], s["reponse_en_attente"] = x, False, "image", None
            if x != x0:
                s["acc"] = 0.0             # temps de jeu de l'énigme (en reprise, on garde ce qui était déjà joué)
            bonus = gain0 if x == x0 else 0.0
            note = None
            res = {"enigme": x, "statut": "temps_ecoule", "proposition": None, "image": None, "temps": 0.0}

            for y in range(y0 if x == x0 else 1, CONNEXION_NB_IMAGES + 1):
                reprise = (x == x0 and y == y0 and budget0 is not None)
                budget = budget0 if reprise else (s.get("sec_image") or CONNEXION_SEC_PAR_IMAGE) + bonus
                msg = await _cx_envoyer_image(s, x, y, budget, 0.0 if reprise else bonus,
                                              note="🔄 *Reprise après redémarrage.*" if reprise else note)
                note = None
                t_img = s["deadline_nominal"] - budget
                tag = (x, y)
                evt = await _cx_attendre(
                    s, lambda e: e[0] in ("next", "repondre") and e[1] == tag, s["deadline"])

                if evt is not None and evt[0] == "repondre":
                    # Fenêtre d'écriture : le chrono de l'image est en pause
                    restant = s["restant_au_clic"]
                    soumis = await _cx_attendre(
                        s, lambda e: e[0] == "soumis" and e[1] == tag, s["fenetre_fin"])
                    # Tout ce qui suit est synchrone (aucun await) : plus aucune réponse ne peut s'intercaler
                    s["cur"], s["phase"] = None, "image"
                    s["acc"] += time.time() - t_img
                    _cx_arriere_plan(_cx_retirer_boutons(msg))
                    if soumis is not None:
                        res.update(statut="propose", proposition=soumis[3], image=y)
                        _cx_arriere_plan(_cx_log_reponse(s, x, y, soumis[3]))
                        break
                    bonus = restant                      # rien écrit : image suivante directement, comme un Next
                    res["statut"] = "passee"
                    note = f"⏭️ *Aucune réponse écrite en {CONNEXION_SEC_SAISIE} s : image suivante.*"
                else:
                    s["cur"] = None
                    s["acc"] += time.time() - t_img
                    _cx_arriere_plan(_cx_retirer_boutons(msg))
                    if evt is None:                      # chrono écoulé : image suivante, sans temps gagné
                        bonus = 0.0
                        res["statut"] = "temps_ecoule"
                    else:                                # Next : temps non utilisé -> image suivante
                        bonus = max(0.0, s["deadline_nominal"] - evt[2])
                        res["statut"] = "passee"

            res["temps"] = s["acc"]
            s["resultats"].append(res)
            connexion_sauvegarder()
            if res["statut"] == "propose":
                await channel.send(f"💡 Réponse enregistrée pour l'énigme **{x}/{CONNEXION_NB_ENIGMES}**.")
            elif res["statut"] == "passee":
                await channel.send(f"⏭️ Énigme **{x}/{CONNEXION_NB_ENIGMES}** passée, sans réponse.")
            else:
                await channel.send(f"⌛ Temps écoulé pour l'énigme **{x}/{CONNEXION_NB_ENIGMES}**, sans réponse.")

        s["etat"] = "fini"
    except asyncio.CancelledError:
        # Arrêt du bot (ou /connexion arrêter, qui a déjà retiré la session) : on ne touche PAS à la sauvegarde,
        # pour que l'épreuve reprenne au prochain démarrage.
        raise
    except Exception as e:
        interrompue = True
        s["etat"] = "arrete"
        print(f"❌ Erreur dans l'épreuve Connexion : {e}")
        try:
            await channel.send(f"❌ Erreur interne pendant l'épreuve : `{e}`")
        except Exception:
            pass
    # Fin normale (ou erreur) : l'épreuve n'a plus à être reprise
    if SESSIONS_CONNEXION.get(s["salon"]) is s:
        del SESSIONS_CONNEXION[s["salon"]]
        connexion_sauvegarder()
    await _cx_envoyer_recap(s, interrompue)


@bot.tree.command(
    name="connexion",
    description="(Orga) Épreuve Connexion : démarrer pour un candidat, voir les réponses, ou arrêter."
)
@app_commands.describe(
    action="Que faire dans ce salon ?",
    candidat="Le candidat qui joue (obligatoire pour démarrer)",
    forcer="Démarrer même si des images CX-Y sont introuvables",
    malus="Malus visuel sur les images du candidat (par défaut : aucun)",
    temps_reduit="Malus temps : 20 s par image au lieu de 30",
    indice_en_4="Avantage : image 5 (indice) en 4e position, image 4 en 5e, et +10 s par image"
)
@app_commands.choices(action=[
    app_commands.Choice(name="▶️ Démarrer (poste les règles)", value="demarrer"),
    app_commands.Choice(name="📋 Voir les réponses (en cours ou dernière épreuve)", value="reponses"),
    app_commands.Choice(name="🛑 Arrêter (récap partiel)", value="arreter"),
])
@app_commands.choices(malus=[
    app_commands.Choice(name="Aucun malus", value="aucun"),
    app_commands.Choice(name="⚫ Images en noir et blanc", value="nb"),
    app_commands.Choice(name="🌫️ Images 1 et 3 légèrement floutées", value="flou"),
    app_commands.Choice(name="⚫🌫️ Noir et blanc + flou (1 et 3)", value="nb_flou"),
])
@app_commands.check(est_orga_ou_admin)
async def connexion(
    interaction: discord.Interaction,
    action: app_commands.Choice[str],
    candidat: discord.Member = None,
    forcer: bool = False,
    malus: app_commands.Choice[str] = None,
    temps_reduit: bool = False,
    indice_en_4: bool = False
):
    cid = interaction.channel_id
    act = action.value if isinstance(action, app_commands.Choice) else action

    if act == "reponses":
        s = SESSIONS_CONNEXION.get(cid)
        if s:
            embed = connexion_recap_embed(s, False)
            embed.title = "📋 RÉPONSES — ÉPREUVE CONNEXION (EN COURS)"
            if s["etat"] == "en_cours":
                embed.description += f"\n\n▶️ En cours : énigme {s['enigme']}/{CONNEXION_NB_ENIGMES}, image {s['image']}/{CONNEXION_NB_IMAGES}"
            else:
                embed.description += "\n\n⏳ En attente du lancement par le candidat."
        else:
            try:
                with open(CONNEXION_ARCHIVE, "r", encoding="utf-8") as f:
                    archives = [e for e in json.load(f) if e.get("salon") == cid]
            except (FileNotFoundError, ValueError):
                archives = []
            if not archives:
                await interaction.response.send_message("ℹ️ Aucune épreuve Connexion enregistrée pour ce salon.", ephemeral=True)
                return
            e = archives[-1]
            embed = connexion_recap_embed({"resultats": e["resultats"], "uid": e["uid"]}, e.get("interrompue", False))
            embed.title = f"📋 RÉPONSES — DERNIÈRE ÉPREUVE CONNEXION ({e['date'].replace('T', ' ')})"
        await interaction.response.send_message(embed=embed, ephemeral=True)
        return

    if act == "arreter":
        s = SESSIONS_CONNEXION.pop(cid, None)
        if not s:
            await interaction.response.send_message("❌ Aucune épreuve Connexion en cours ici.", ephemeral=True)
            return
        s["etat"] = "arrete"
        s["cur"] = None
        if s["task"] and not s["task"].done():
            s["task"].cancel()
        connexion_sauvegarder()
        await interaction.response.send_message("🛑 Épreuve Connexion arrêtée par un orga.")
        await _cx_envoyer_recap(s, interrompue=True)
        return

    # démarrer
    if candidat is None:
        await interaction.response.send_message("❌ Précise le **candidat** qui joue.", ephemeral=True)
        return
    if candidat.bot:
        await interaction.response.send_message("❌ Le candidat ne peut pas être un bot.", ephemeral=True)
        return
    if cid in SESSIONS_CONNEXION:
        await interaction.response.send_message(
            "⚠️ Une épreuve Connexion est déjà en cours ici. Arrête-la avec `/connexion action:Arrêter`.", ephemeral=True)
        return

    await interaction.response.defer(ephemeral=True)
    images = await asyncio.to_thread(connexion_indexer_images)
    manquantes = [f"C{x}-{y}" for x in range(1, CONNEXION_NB_ENIGMES + 1)
                  for y in range(1, CONNEXION_NB_IMAGES + 1) if (x, y) not in images]
    if manquantes and not forcer:
        liste = ", ".join(manquantes[:30]) + (" …" if len(manquantes) > 30 else "")
        await interaction.followup.send(
            f"❌ **{len(manquantes)} image(s) introuvable(s)** : {liste}\n"
            "Mets-les à côté de `bot.py` (ou dans un sous-dossier), nommées `C1-1.png`, `C1-2.webp`... "
            "Ou relance avec `forcer: True` pour démarrer quand même.", ephemeral=True)
        return
    if cid in SESSIONS_CONNEXION:   # une autre commande a pu démarrer pendant l'indexation
        await interaction.followup.send("⚠️ Une épreuve Connexion est déjà en cours ici.", ephemeral=True)
        return

    s = _cx_nouvelle_session(cid, interaction.channel, candidat.id, images)
    s["malus"] = (malus.value if isinstance(malus, app_commands.Choice) else malus) or "aucun"
    if temps_reduit:
        s["sec_image"] = CONNEXION_SEC_PAR_IMAGE_MALUS
    s["inverse_45"] = bool(indice_en_4)
    if indice_en_4:
        s["sec_image"] = (s["sec_image"] or CONNEXION_SEC_PAR_IMAGE) + CONNEXION_BONUS_AVANTAGE
    SESSIONS_CONNEXION[cid] = s
    msg_regles = await interaction.channel.send(content=candidat.mention, embed=connexion_regles_embed(candidat, s["sec_image"], s["inverse_45"]),
                                                view=ConnexionDemarrerVue(s))
    s["msg_id"] = getattr(msg_regles, "id", None)
    connexion_sauvegarder()
    msg = f"✅ Règles envoyées à {candidat.mention} : l'épreuve démarre quand il clique sur **Lancer l'épreuve**."
    libelles = {"nb": "⚫ noir et blanc", "flou": "🌫️ flou (images 1 et 3)", "nb_flou": "⚫🌫️ noir et blanc + flou sur les images 1 et 3"}
    if temps_reduit:
        msg += f"\n⏱️ **Malus temps** : {CONNEXION_SEC_PAR_IMAGE_MALUS} s par image au lieu de {CONNEXION_SEC_PAR_IMAGE} s (indiqué dans les règles)."
    if indice_en_4:
        msg += (f"\n🎁 **Avantage actif** : l'image 5 (indice) arrive en 4e position, l'image 4 en 5e, "
                f"et +{CONNEXION_BONUS_AVANTAGE} s par image → {s['sec_image']} s par image (indiqué dans les règles).")
    if s["malus"] in libelles:
        msg += f"\n⚠️ **Malus actif** : images en {libelles[s['malus']]} pour ce candidat (il n'en est pas informé dans les règles)."
    if manquantes:
        msg += f"\n⚠️ {len(manquantes)} image(s) manquante(s) : {', '.join(manquantes[:30])}"
    if not bot.get_channel(CHAN_LOGS_ORGA_ID):
        msg += ("\n⚠️ **Salon des logs orgas introuvable** (`CHAN_LOGS_ORGA_ID`) : les réponses ne seront pas envoyées en direct. "
                "Tu pourras toujours les voir avec `/connexion action:Voir les réponses`.")
    await interaction.followup.send(msg, ephemeral=True)


# ==========================================
# DÉMARRAGE DU BOT
# ==========================================
bot.run(TOKEN)
