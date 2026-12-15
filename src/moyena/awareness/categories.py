"""A built-in table from bundle id to ``AppCategory``. No Qt, no macOS.

A category says what kind of app it is, never what the user is doing in it.
Bundle ids are matched case-insensitively; anything not listed is ``OTHER``.
The table is data only: nothing here reads, logs or stores an app identity.
"""

from __future__ import annotations

from moyena.awareness.model import AppCategory

_C = AppCategory

_TABLE: dict[AppCategory, tuple[str, ...]] = {
    _C.CODE: (
        # editors and IDEs
        "com.apple.dt.Xcode",
        "com.microsoft.VSCode",
        "com.microsoft.VSCodeInsiders",
        "com.vscodium",
        "com.todesktop.230313mzl4w4u92",  # Cursor
        "com.exafunction.windsurf",
        "dev.zed.Zed",
        "dev.zed.Zed-Preview",
        "com.sublimetext.3",
        "com.sublimetext.4",
        "com.sublimemerge",
        "com.panic.Nova",
        "com.barebones.bbedit",
        "org.vim.MacVim",
        "org.gnu.Emacs",
        "com.google.android.studio",
        "com.github.GitHubClient",
        "com.fournova.Tower3",
        "com.axosoft.gitkraken",
        "com.postmanlabs.mac",
        # terminals
        "com.apple.Terminal",
        "com.googlecode.iterm2",
        "dev.warp.Warp-Stable",
        "net.kovidgoyal.kitty",
        "org.alacritty",
        "io.alacritty",
        "com.mitchellh.ghostty",
        "co.zeit.hyper",
        "com.github.wez.wezterm",
    ),
    _C.BROWSER: (
        "com.apple.Safari",
        "com.apple.SafariTechnologyPreview",
        "com.google.Chrome",
        "com.google.Chrome.beta",
        "com.google.Chrome.dev",
        "com.google.Chrome.canary",
        "org.chromium.Chromium",
        "org.mozilla.firefox",
        "org.mozilla.firefoxdeveloperedition",
        "org.mozilla.nightly",
        "com.microsoft.edgemac",
        "com.brave.Browser",
        "company.thebrowser.Browser",  # Arc
        "com.operasoftware.Opera",
        "com.vivaldi.Vivaldi",
        "app.zen-browser.zen",
        "com.kagi.kagimacOS",  # Orion
        "org.torproject.torbrowser",
    ),
    _C.CHAT_AI: (
        "com.anthropic.claudefordesktop",
        "com.openai.chat",
        "ai.perplexity.mac",
        "com.google.GeminiMacOS",
        "com.microsoft.copilot-mac",
    ),
    _C.MESSAGING: (
        "com.apple.mail",
        "com.apple.MobileSMS",
        "com.tinyspeck.slackmacgap",
        "com.hnc.Discord",
        "ru.keepcoder.Telegram",
        "org.telegram.desktop",
        "net.whatsapp.WhatsApp",
        "org.whispersystems.signal-desktop",
        "com.facebook.archon",  # Messenger
        "com.microsoft.Outlook",
        "com.readdle.SparkDesktop",
        "com.readdle.smartemail-Mac",
        "com.superhuman.electron",
        "com.mimestream.Mimestream",
        "it.bloop.airmail2",
        "com.freron.MailMate",
        "com.CanaryMail.mac",
        "com.electron.element",
    ),
    _C.MEETING: (
        "us.zoom.xos",
        "com.microsoft.teams",
        "com.microsoft.teams2",
        "com.apple.FaceTime",
        "com.cisco.webexmeetingsapp",
        "com.webex.meetingmanager",
        "Cisco-Systems.Spark",  # Webex
        "com.skype.skype",
        "com.google.meet",
        "co.teamport.around",
        "com.gotomeeting.GoToMeeting",
        "com.logmein.GoToMeeting",
    ),
    _C.DOCUMENTS: (
        "com.apple.iWork.Pages",
        "com.apple.iWork.Numbers",
        "com.apple.iWork.Keynote",
        "com.apple.Notes",
        "com.apple.TextEdit",
        "com.apple.Preview",
        "com.microsoft.Word",
        "com.microsoft.Excel",
        "com.microsoft.Powerpoint",
        "com.microsoft.onenote.mac",
        "com.adobe.Acrobat.Pro",
        "com.adobe.Reader",
        "md.obsidian",
        "notion.id",
        "net.shinyfrog.bear",
        "com.ulyssesapp.mac",
        "com.literatureandlatte.scrivener3",
        "abnerworks.Typora",
        "com.evernote.Evernote",
        "com.agiletortoise.Drafts-OSX",
        "com.lukilabs.lukiapp",  # Craft
        "org.libreoffice.script",
        "com.google.drivefs",
    ),
    _C.DESIGN: (
        "com.figma.Desktop",
        "com.bohemiancoding.sketch3",
        "com.adobe.Photoshop",
        "com.adobe.illustrator",
        "com.adobe.InDesign",
        "com.adobe.xd",
        "com.adobe.LightroomClassicCC7",
        "com.pixelmatorteam.pixelmator.x",
        "com.pixelmatorteam.pixelmator",
        "com.seriflabs.affinitydesigner2",
        "com.seriflabs.affinityphoto2",
        "com.seriflabs.affinitypublisher2",
        "com.apple.FinalCut",
        "com.apple.logic10",
        "com.apple.garageband10",
        "com.blackmagic-design.DaVinciResolve",
        "org.blenderfoundation.blender",
        "com.framer.electron",
        "com.linearity.curve",
    ),
    _C.MEDIA: (
        "com.apple.Music",
        "com.apple.TV",
        "com.apple.podcasts",
        "com.apple.QuickTimePlayerX",
        "com.apple.Photos",
        "com.apple.iBooksX",
        "com.spotify.client",
        "org.videolan.vlc",
        "com.colliderli.iina",
        "com.amazon.music",
        "com.tidal.desktop",
        "tv.plex.desktop",
    ),
    _C.GAMES: (
        "com.valvesoftware.steam",
        "com.epicgames.EpicGamesLauncher",
        "net.battle.app",
        "com.mojang.minecraftlauncher",
        "com.apple.Chess",
        "com.apple.games",
        "com.gog.galaxy",
    ),
    _C.SYSTEM: (
        "com.apple.finder",
        "com.apple.systempreferences",
        "com.apple.ActivityMonitor",
        "com.apple.AppStore",
        "com.apple.Console",
        "com.apple.DiskUtility",
        "com.apple.keychainaccess",
        "com.apple.Passwords",
        "com.apple.SystemProfiler",
        "com.apple.ScreenSharing",
    ),
}

# Families whose bundle ids carry an edition or version: JetBrains IDEs
# (com.jetbrains.pycharm.ce, com.jetbrains.intellij) and Adobe Premiere Pro.
_PREFIXES: tuple[tuple[str, AppCategory], ...] = (
    ("com.jetbrains.", _C.CODE),
    ("com.adobe.premierepro", _C.DESIGN),
    ("com.adobe.aftereffects", _C.DESIGN),
)

CATEGORIES: dict[str, AppCategory] = {
    bundle_id.casefold(): category for category, ids in _TABLE.items() for bundle_id in ids
}
"""Bundle id (case-folded) -> category."""


def category_for(bundle_id: str | None) -> AppCategory:
    """The kind of app a bundle id belongs to; ``OTHER`` when not listed."""
    if not bundle_id:
        return AppCategory.OTHER
    key = bundle_id.strip().casefold()
    found = CATEGORIES.get(key)
    if found is not None:
        return found
    for prefix, category in _PREFIXES:
        if key.startswith(prefix):
            return category
    return AppCategory.OTHER
