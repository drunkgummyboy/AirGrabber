"""The Dutch interface texts (app/i18n.py): the English text → its Dutch one, grouped by the
file that shows them. Friendly, informal Dutch ("je") that reads well in Flanders and the
Netherlands, and short: buttons and chips have little room. Keep every {placeholder} of the
English text. tests/test_i18n.py checks that every translated text has its entry here and that
none is left over. Stdlib only."""

from __future__ import annotations

NL: dict[str, str] = {
    # main.py
    "AirGrabber hit an unrecoverable error.\n\nDetails are in:\n{path}":
        "AirGrabber liep vast op een fout die niet te herstellen is.\n\nDe details staan in:\n{path}",
    # app/models/settings.py
    "Use a number, like 2.5": "Gebruik een getal, zoals 2,5",
    "Use a size above 0": "Gebruik een grootte boven 0",
    "Use a full address like https://nas.local:5001":
        "Gebruik een volledig adres zoals https://nas.local:5001",
    "The first number can't be bigger than the second":
        "Het eerste getal mag niet groter zijn dan het tweede",
    "Choose a folder": "Kies een map",
    "English": "Engels",
    "Dutch": "Nederlands",
    "German": "Duits",
    "French": "Frans",
    "Spanish": "Spaans",
    "Italian": "Italiaans",
    "Portuguese": "Portugees",
    "Portuguese (Brazil)": "Portugees (Brazilië)",
    "Swedish": "Zweeds",
    "Danish": "Deens",
    "Norwegian": "Noors",
    "Finnish": "Fins",
    "Polish": "Pools",
    "Czech": "Tsjechisch",
    "Slovak": "Slowaaks",
    "Hungarian": "Hongaars",
    "Romanian": "Roemeens",
    "Greek": "Grieks",
    "Turkish": "Turks",
    "Russian": "Russisch",
    "Ukrainian": "Oekraïens",
    "Arabic": "Arabisch",
    "Hebrew": "Hebreeuws",
    "Hindi": "Hindi",
    "Indonesian": "Indonesisch",
    "Japanese": "Japans",
    "Korean": "Koreaans",
    "Chinese (simplified)": "Chinees (vereenvoudigd)",
    "Chinese (traditional)": "Chinees (traditioneel)",
    # app/ui/main_window.py
    "Open Settings to update": "Open Instellingen om bij te werken",
    "Installs the downloaded update and restarts AirGrabber":
        "Installeert de gedownloade update en start AirGrabber opnieuw",
    "Connected to Prowlarr on this PC · added {sites} to your sites":
        "Verbonden met Prowlarr op deze pc · {sites} toegevoegd aan je sites",
    "Connected to Prowlarr on this PC": "Verbonden met Prowlarr op deze pc",
    "Prowlarr: added {sites} to your sites": "Prowlarr: {sites} toegevoegd aan je sites",
    "Updated to v{version}": "Bijgewerkt naar v{version}",
    "Back on v{back}. AirGrabber waits for a version newer than v{left}.": (
        "Weer op v{back}. AirGrabber wacht op een versie nieuwer dan v{left}."
    ),
    "v{left} didn't start, so AirGrabber went back to v{back}. It waits for a newer version.": (
        "v{left} startte niet, dus AirGrabber ging terug naar v{back}. Het wacht op een nieuwere versie."
    ),
    "⚠ Could not go back to the older version.": "⚠ Teruggaan naar de oudere versie is niet gelukt.",
    "Going back to the older version. Restarting…": "Terug naar de oudere versie. Opnieuw starten…",
    "The new app": "De nieuwe app",
    "You chose the old window. The new app is still on this PC, and switching to it restarts "
    "AirGrabber.": "Je koos het oude venster. De nieuwe app staat nog op deze pc, en "
    "overschakelen start AirGrabber opnieuw.",
    "Use the new app again": "De nieuwe app weer gebruiken",
    "⚠ Couldn't switch: the choice wasn't saved, so nothing changed.": "⚠ Overschakelen "
    "lukte niet: de keuze is niet opgeslagen, dus er is niets veranderd.",
    "Not happy with this version?": "Niet tevreden met deze versie?",
    "Something not working?": "Werkt er iets niet?",
    "This puts AirGrabber's logs in one file on your desktop, so you can send it to whoever helps you with AirGrabber. It holds no passwords, keys or file names, and nothing is sent by itself.":
        "Dit zet de logboeken van AirGrabber in één bestand op je bureaublad, zodat je het kunt sturen naar wie je met AirGrabber helpt. Er staan geen wachtwoorden, sleutels of bestandsnamen in, en er wordt niets vanzelf verstuurd.",
    "Make a report file": "Rapportbestand maken",
    "The report file is on your desktop: send it to whoever helps you.":
        "Het rapportbestand staat op je bureaublad: stuur het naar wie je helpt.",
    "The report file is in the folder that just opened: send it to whoever helps you.":
        "Het rapportbestand staat in de map die net openging: stuur het naar wie je helpt.",
    "AirGrabber couldn't make the report file, so try again.":
        "AirGrabber kon het rapportbestand niet maken, dus probeer het opnieuw.",
    "AirGrabber keeps the version from before its last update. If you go back, it waits for a version newer than this one.": (
        "AirGrabber bewaart de versie van vóór de laatste update. Ga je terug, dan wacht het op een versie nieuwer dan deze."
    ),
    "AirGrabber restarts on the older version. Your library and settings stay, unless this version changed how they are stored: then they return to how they were just before the update.": (
        "AirGrabber start opnieuw op de oudere versie. Je bibliotheek en instellingen blijven, tenzij deze "
        "versie de manier van opslaan veranderde: dan gaan ze terug naar hoe ze vlak voor de update waren."
    ),
    "Go back to version {version}": "Terug naar versie {version}",
    "Go back to version {version}?": "Terug naar versie {version}?",
    "Go back": "Teruggaan",
    "Version {version} was undone on this PC. AirGrabber waits for a newer one.": (
        "Versie {version} is op deze pc ongedaan gemaakt. AirGrabber wacht op een nieuwere."
    ),
    "{quality} · picked automatically": "{quality} · automatisch gekozen",
    "Picked automatically": "Automatisch gekozen",
    "{label} is downloading": "{label} wordt gedownload",
    "{label} · downloading (picked automatically)":
        "{label} · wordt gedownload (automatisch gekozen)",
    "Couldn't find {label}": "{label} niet gevonden",
    "No good download turned up in {days} days. Choose one yourself from the calendar.":
        "In {days} dagen dook er geen goede download op. Kies er zelf een in de kalender.",
    "picked automatically from your watchlist": "automatisch gekozen uit je kijklijst",
    "Downloaded {title}": "{title} gedownload",
    "Downloaded {title} ({how})": "{title} gedownload ({how})",
    "No good download turned up in {days} days. Choose one yourself from your watchlist on the Movies page.":
        "In {days} dagen dook er geen goede download op. Kies er zelf een in je kijklijst op de pagina Films.",
    "Automatic download didn't work": "Automatisch downloaden is mislukt",
    "Series": "Series",
    "Movies": "Films",
    "Calendar": "Kalender",
    "Discover": "Ontdekken",
    "Tracked": "Mijn series",
    "{app} — Track your shows. Grab your movies.": "{app} — Volg je series. Haal je films binnen.",
    "Search shows & movies…": "Zoek series en films…",
    "Search": "Zoeken",
    "Settings": "Instellingen",
    "v{current} · v{latest} on GitHub": "v{current} · v{latest} op GitHub",
    "⬆ Update to v{version}": "⬆ Bijwerken naar v{version}",
    "⬆ Restart to update": "⬆ Herstart om bij te werken",
    "AirGrabber {version} is ready. It installs when you close AirGrabber.":
        "AirGrabber {version} staat klaar en wordt geïnstalleerd als je AirGrabber sluit.",
    "⚠ Update failed: {error}": "⚠ Bijwerken mislukt: {error}",
    "Updated to v{version}. Restarting…": "Bijgewerkt naar v{version}. AirGrabber start opnieuw…",
    "last synced {date}": "laatst bijgewerkt {date}",
    "not synced yet": "nog niet bijgewerkt",
    "{shows} tracked shows · {episodes} episodes cached · {synced}":
        "{shows} gevolgde series · {episodes} afleveringen bewaard · {synced}",
    "Syncing library… {done}/{total}": "Bibliotheek bijwerken… {done}/{total}",
    # app/ui/settings_dialog.py
    "Quality": "Kwaliteit",
    "Automatic": "Automatisch",
    "Looks": "Uiterlijk",
    "Downloading": "Downloaden",
    "App": "App",
    "What happens when you click Download.": "Wat er gebeurt als je op Downloaden klikt.",
    "Open in my torrent program on this PC": "Openen in mijn torrentprogramma op deze pc",
    "Each download opens in your torrent program by itself. Best for most people.":
        "Elke download opent vanzelf in je torrentprogramma. Het beste voor de meeste mensen.",
    "Send to a torrent program on my NAS or another computer":
        "Naar een torrentprogramma op mijn NAS of andere pc",
    "For a NAS or home server (Synology, qBittorrent, Transmission).":
        "Voor een NAS of thuisserver (Synology, qBittorrent, Transmission).",
    "qBittorrent on this PC (set up by AirGrabber)": "qBittorrent op deze pc (ingesteld door AirGrabber)",
    "Save .torrent files to a folder": ".torrent-bestanden in een map opslaan",
    "For a watch folder, for example on a NAS.": "Voor een bewaakte map, bijvoorbeeld op een NAS.",
    "For one episode. Season packs ignore the size.":
        "Voor één aflevering. Bij een volledig seizoen telt de grootte niet.",
    "For one film.": "Voor één film.",
    "If nothing matches, AirGrabber takes the closest match: the right quality first, then the size nearest your range. Leave a size empty for no limit.":
        "Past er niets, dan neemt AirGrabber wat er het dichtst bij komt: eerst de juiste kwaliteit, dan de grootte die het dichtst bij je bereik ligt. Laat een grootte leeg voor geen limiet.",
    "In the background": "Op de achtergrond",
    "Needed for new episodes to download while the window is closed.":
        "Nodig om nieuwe afleveringen te downloaden terwijl het venster dicht is.",
    "Keep running in the tray when I close the window":
        "Blijf actief in het systeemvak als ik het venster sluit",
    "Start AirGrabber when Windows starts": "AirGrabber starten als Windows opstart",
    "Download new episodes for shows I start following":
        "Nieuwe afleveringen downloaden van series die ik ga volgen",
    "Download films I add to my watchlist when they're out":
        "Films die ik op mijn kijklijst zet downloaden zodra ze uit zijn",
    "TMDB key": "TMDB-sleutel",
    "A free code from themoviedb.org that lets AirGrabber ask TMDB for this information. Without it, the Movies and Discover pages stay empty. Your shows and the Calendar work without it.":
        "Een gratis code van themoviedb.org waarmee AirGrabber deze informatie aan TMDB kan vragen. Zonder sleutel blijven de pagina's Films en Ontdekken leeg. Je series en de Kalender werken ook zonder.",
    "Show and film information and pictures come from TVmaze and TMDB. This product uses the TMDB API but is not endorsed or certified by TMDB.":
        "Informatie en afbeeldingen van series en films komen van TVmaze en TMDB. Dit product gebruikt de TMDB API, maar wordt niet door TMDB ondersteund of gecertificeerd.",
    "How do I get a free key?": "Hoe krijg ik een gratis sleutel?",
    "Calendar view": "Kalenderweergave",
    "Weeks: a grid of whole weeks, you choose how many on the Calendar. Rolling week: one row with today in the middle, three days back and three ahead.":
        "Weken: een raster van hele weken, op de Kalender kies je hoeveel. Doorlopende week: één rij met vandaag in het midden, drie dagen terug en drie vooruit.",
    "Weeks": "Weken",
    "Rolling week": "Doorlopende week",
    "Week starts on": "Week begint op",
    "Theme": "Thema",
    "Light or dark. Follow Windows uses the same look as your other Windows apps.":
        "Licht of donker. Zoals Windows gebruikt hetzelfde uiterlijk als je andere Windows-apps.",
    "Language": "Taal",
    "The language of AirGrabber's pages, buttons and messages.":
        "De taal van de pagina's, knoppen en meldingen van AirGrabber.",
    "Restart AirGrabber to switch the language": "Herstart AirGrabber om van taal te wisselen",
    "Restart now": "Nu herstarten",
    "Accent colour": "Accentkleur",
    "The colour of buttons, chosen items and links.":
        "De kleur van knoppen, gekozen onderdelen en links.",
    "Applies after a restart": "Geldt na een herstart",
    "Info window": "Infovenster",
    "Where a film's or series' info window shows its releases.":
        "Waar het infovenster van een film of serie de releases toont.",
    "Side by side": "Naast elkaar",
    "Tabs": "Tabbladen",
    "Spotlight": "Spotlight",
    "Move the spotlight to the next title by itself":
        "Spotlight wisselt vanzelf naar de volgende titel",
    "Show the spotlight at the top of the window": "Spotlight bovenaan het venster tonen",
    "Look, download quality, card size and language, each with one click.":
        "Uiterlijk, downloadkwaliteit, kaartgrootte en taal, elk met één klik.",
    "New versions download in the background and are installed when AirGrabber closes.":
        "Nieuwe versies worden op de achtergrond gedownload en geïnstalleerd als AirGrabber sluit.",
    "Install updates automatically": "Updates automatisch installeren",
    "Websites AirGrabber searches by itself.": "Websites waarop AirGrabber zelf zoekt.",
    "Skip releases with these words": "Releases met deze woorden overslaan",
    "Separate with commas, for example: cam, telesync":
        "Scheid met komma's, bijvoorbeeld: cam, telesync",
    "Prefer releases from": "Liefst releases van",
    "Release groups whose releases come first.": "Releasegroepen waarvan de releases voorrang krijgen.",
    "Full HD (1080p)": "Full HD (1080p)",
    "HD (720p)": "HD (720p)",
    "4K (2160p)": "4K (2160p)",
    "Smaller files (1080p x265)": "Kleinere bestanden (1080p x265)",
    "Any quality": "Elke kwaliteit",
    "Follow Windows": "Zoals Windows",
    "Dark": "Donker",
    "Light": "Licht",
    "Series quality": "Kwaliteit series",
    "Movies quality": "Kwaliteit films",
    "Series size": "Grootte series",
    "Movies size": "Grootte films",
    "Prowlarr URL": "Prowlarr-URL",
    "Prowlarr API key": "Prowlarr-API-sleutel",
    "Cancel": "Annuleren",
    "Reinstall qBittorrent…":
        "qBittorrent opnieuw installeren…",
    "Reinstall qBittorrent?":
        "qBittorrent opnieuw installeren?",
    "Repair":
        "Herstellen",
    "Installs qBittorrent again over itself. Your torrents and its settings stay.":
        "Installeert qBittorrent opnieuw over zichzelf heen. Je torrents en de instellingen blijven.",
    "Clean start":
        "Schone start",
    "Also puts qBittorrent's settings and torrent list aside, in a folder beside them, and sets it up anew. Downloaded files stay where they are.":
        "Zet ook de instellingen en torrentlijst van qBittorrent opzij, in een map ernaast, en stelt het opnieuw in. Gedownloade bestanden blijven waar ze zijn.",
    "Close qBittorrent first. Windows may ask for permission.":
        "Sluit qBittorrent eerst. Windows kan om toestemming vragen.",
    "qBittorrent is open. Close it (also from the tray), then try again.":
        "qBittorrent is geopend. Sluit het (ook vanuit het systeemvak) en probeer het opnieuw.",
    "Reinstalling… Windows may ask for permission":
        "Opnieuw installeren… Windows kan om toestemming vragen",
    "Couldn't reinstall qBittorrent.":
        "qBittorrent kon niet opnieuw worden geïnstalleerd.",
    "Reinstalling qBittorrent…":
        "qBittorrent opnieuw installeren…",
    "Save": "Opslaan",
    "Browse": "Bladeren",
    "between": "tussen",
    "and": "en",
    "Choose…": "Kiezen…",
    "Check": "Controleren",
    "Version {version}": "Versie {version}",
    "Check for updates": "Updates zoeken",
    "API key": "API-sleutel",
    "Test connection": "Verbinding testen",
    "Saving and testing…": "Opslaan en testen…",
    "Testing…": "Testen…",
    "Checking GitHub…": "GitHub nakijken…",
    "✓ You have the latest version.": "✓ Je hebt de nieuwste versie.",
    "{version} is on GitHub. This development copy is not updated in place.":
        "{version} staat op GitHub. Deze ontwikkelkopie wordt niet ter plaatse bijgewerkt.",
    "Version {version} is available. AirGrabber restarts to finish.":
        "Versie {version} is beschikbaar. AirGrabber herstart om af te ronden.",
    "Update to {version}": "Bijwerken naar {version}",
    "Finished downloads": "Voltooide downloads",
    "Your torrent program's download folder. MediaForge watches it, and the Downloads page looks there for free space and your files.":
        "De downloadmap van je torrentprogramma. MediaForge houdt hem in de gaten, en de pagina Downloads kijkt er voor vrije ruimte en je bestanden.",
    "User name": "Gebruikersnaam",
    "Password": "Wachtwoord",
    # app/ui/remote_program_form.py
    "video/tv — empty: Download Station's default":
        "video/tv — leeg: standaardmap van Download Station",
    "/downloads/tv — empty: qBittorrent's default":
        "/downloads/tv — leeg: standaardmap van qBittorrent",
    "/downloads/tv — empty: Transmission's default":
        "/downloads/tv — leeg: standaardmap van Transmission",
    "Program": "Programma",
    "Address": "Adres",
    "Destination folder": "Doelmap",
    "Verify the certificate (https)": "Het certificaat controleren (https)",
    "Some releases have no .torrent file, only a magnet link.":
        "Sommige releases hebben geen .torrent-bestand, alleen een magnetlink.",
    "Those can't be saved to a folder.": "Die kunnen niet in een map worden opgeslagen.",
    "Change": "Wijzigen",
    "Set up a torrent program to receive them": "Stel een torrentprogramma in om ze te ontvangen",
    "Destination folder (optional)": "Doelmap (optioneel)",
    "Films folder": "Map voor films",
    "Leave empty to use the same folder": "Laat leeg om dezelfde map te gebruiken",
    "{program} at {host}": "{program} op {host}",
    "Those are sent to {where}.": "Die gaan naar {where}.",
    # app/ui/prowlarr_panel.py
    " · a free helper program that searches many more sites":
        " · een gratis hulpprogramma dat op veel meer sites zoekt",
    "Windows will ask for permission once; AirGrabber then sets it up":
        "Windows vraagt één keer toestemming; daarna stelt AirGrabber het in",
    "Use a Prowlarr on another computer…": "Een Prowlarr op een andere computer gebruiken…",
    "Checking…": "Controleren…",
    "Couldn't install it automatically.": "Automatisch installeren is niet gelukt.",
    "✓ Connected to Prowlarr on this PC": "✓ Verbonden met Prowlarr op deze pc",
    "✓ Connected to Prowlarr at {address}": "✓ Verbonden met Prowlarr op {address}",
    "Prowlarr is installed but isn't answering. Restart your PC, or open it from the Start menu.":
        "Prowlarr is geïnstalleerd maar antwoordt niet. Herstart je pc, of open het via het Startmenu.",
    "Prowlarr isn't installed": "Prowlarr is niet geïnstalleerd",
    "Not connected": "Niet verbonden",
    "{n} site": "{n} site",
    "{n} sites": "{n} sites",
    "Get Prowlarr": "Prowlarr downloaden",
    "Install Prowlarr": "Prowlarr installeren",
    "Use AirGrabber's own": "AirGrabber's eigen Prowlarr gebruiken",
    "The Prowlarr on this PC isn't answering. AirGrabber can use its own instead; the other one is left as it is.": "De Prowlarr op deze pc antwoordt niet. AirGrabber kan in plaats daarvan zijn eigen gebruiken; de andere blijft zoals die is.",
    "The other Prowlarr is answering again, so nothing was changed.": "De andere Prowlarr antwoordt weer, dus er is niets veranderd.",
    "Use the old one again": "De oude weer gebruiken",
    "There is no old Prowlarr to go back to.": "Er is geen oude Prowlarr om naar terug te gaan.",
    "Your old Prowlarr stopped answering, so AirGrabber now uses its own.": "Je oude Prowlarr antwoordde niet meer, dus AirGrabber gebruikt nu zijn eigen.",
    "AirGrabber now uses its own Prowlarr. Your old one is still on this PC.": "AirGrabber gebruikt nu zijn eigen Prowlarr. Je oude staat nog op deze pc.",
    "AirGrabber uses its own Prowlarr, as you chose. Your old one is left as it is.": "AirGrabber gebruikt zijn eigen Prowlarr, zoals je koos. Je oude blijft zoals die is.",
    "AirGrabber's own Prowlarr isn't available for this system.": "AirGrabbers eigen Prowlarr is voor dit systeem niet beschikbaar.",
    "This PC passes its work on to another computer, so AirGrabber's own Prowlarr isn't started here.": "Deze pc geeft zijn werk door aan een andere computer, dus AirGrabbers eigen Prowlarr wordt hier niet gestart.",
    "Another Prowlarr is in use on this PC, so AirGrabber's own isn't started.": "Er wordt al een andere Prowlarr op deze pc gebruikt, dus AirGrabbers eigen wordt niet gestart.",
    "Use Prowlarr": "Prowlarr gebruiken",
    "Open Prowlarr": "Prowlarr openen",
    # app/services/library_setup.py, app/ui/library_setup_dialog.py (Set up my library)
    'Media': 'Media',
    'The Downloads, Series and Movies folders are there.': 'De mappen Downloads, Series en Films staan klaar.',
    "AirGrabber couldn't make the folders there, so choose another place.":
        'AirGrabber kon de mappen daar niet maken, dus kies een andere plek.',
    'Finished downloads: the Downloads folder.': 'Klaar met downloaden: de map Downloads.',
    "AirGrabber now counts what's in Series and Movies.": 'AirGrabber telt nu wat er in Series en Films staat.',
    "Series and Movies couldn't be read yet, so they aren't counted yet.":
        'Series en Films konden nog niet worden gelezen, dus ze tellen nog niet mee.',
    "MediaForge sorts what lands in Downloads: series into Series, films into Movies. What's there already waits for you on MediaForge's page.":
        'MediaForge sorteert wat in Downloads binnenkomt: series naar Series, films naar Films. Wat er al staat, wacht op je op de pagina van MediaForge.',
    "MediaForge can't run ({reason}), so nothing is sorted automatically.":
        'MediaForge kan niet draaien ({reason}), dus er wordt niets vanzelf gesorteerd.',
    'not available': 'niet beschikbaar',
    'qBittorrent saves its downloads in the Downloads folder.': 'qBittorrent bewaart zijn downloads in de map Downloads.',
    "Close qBittorrent to finish: AirGrabber sets its download folder as soon as it's closed.":
        'Sluit qBittorrent om af te ronden: AirGrabber stelt zijn downloadmap in zodra het gesloten is.',
    "qBittorrent's download folder couldn't be changed: set it to {folder} in qBittorrent, Tools › Options › Downloads.":
        'De downloadmap van qBittorrent kon niet worden aangepast: stel die in op {folder} in qBittorrent, Extra › Opties › Downloads.',
    "Set {program}'s download folder to {folder} in {program} itself (its Options or Preferences, under Downloads).":
        'Stel de downloadmap van {program} in op {folder} in {program} zelf (bij Opties of Voorkeuren, onder Downloads).',
    '{program} runs on another device: set its download folder there to {folder} (as that device sees it).':
        '{program} draait op een ander apparaat: stel daar de downloadmap in op {folder} (zoals dat apparaat hem ziet).',
    "AirGrabber saves the .torrent files in Downloads. Set your torrent program's download folder to {folder} too.":
        'AirGrabber bewaart de .torrent-bestanden in Downloads. Stel de downloadmap van je torrentprogramma ook in op {folder}.',
    'your torrent program': 'je torrentprogramma',
    'Set up my library': 'Mijn bibliotheek instellen',
    'Set up my library…': 'Mijn bibliotheek instellen…',
    'AirGrabber makes three folders in one place and sets everything up to use them: downloads arrive in Downloads, and MediaForge sorts them into Series and Movies. Folders that are there already are used as they are.':
        'AirGrabber maakt drie mappen op één plek en stelt alles in om ze te gebruiken: downloads komen in Downloads, en MediaForge sorteert ze naar Series en Films. Mappen die er al zijn, worden gebruikt zoals ze zijn.',
    'Where': 'Waar',
    '{size} free': '{size} vrij',
    'Choose a place for your library.': 'Kies een plek voor je bibliotheek.',
    'What will be there:': 'Wat er komt:',
    'Set up': 'Instellen',
    'Setting up your library…': 'Je bibliotheek wordt ingesteld…',
    'Start with one folder': 'Begin met één map',
    'New to this? AirGrabber makes Downloads, Series and Movies in one place, and sets them up here, in MediaForge and in your torrent program.':
        'Nieuw hiermee? AirGrabber maakt Downloads, Series en Films op één plek, en stelt ze hier, in MediaForge en in je torrentprogramma in.',
    'New to this? Let AirGrabber make your folders.': 'Nieuw hiermee? Laat AirGrabber je mappen maken.',
    'Settings › Folders › Set up my library… makes Downloads, Series and Movies in one place and sets everything up.':
        'Instellingen › Mappen › Mijn bibliotheek instellen… maakt Downloads, Series en Films op één plek en regelt de rest.',
    # app/ui/torrent_app_status.py
    "✓ {name} found": "✓ {name} gevonden",
    "Use qBittorrent instead": "In plaats daarvan qBittorrent gebruiken",
    "AirGrabber installs qBittorrent if it isn't there and sends its downloads to it, so the Downloads page can follow them. Links you click in your browser keep opening in {program}.":
        "AirGrabber installeert qBittorrent als het er nog niet is en stuurt zijn downloads daarheen, zodat de pagina Downloads ze kan volgen. Links waarop je in je browser klikt, blijven openen in {program}.",
    "AirGrabber now sends downloads to qBittorrent. Links you click in your browser still open in {program}.":
        "AirGrabber stuurt downloads nu naar qBittorrent. Links waarop je in je browser klikt, openen nog steeds in {program}.",
    "Use {program} again": "{program} weer gebruiken",
    "qBittorrent is set up, but AirGrabber couldn't send its downloads to it, so {program} stays in use.":
        "qBittorrent is ingesteld, maar AirGrabber kon zijn downloads er niet naartoe sturen, dus {program} blijft in gebruik.",
    "No torrent program found": "Geen torrentprogramma gevonden",
    "Installing… Windows may ask for permission": "Installeren… Windows kan om toestemming vragen",
    "✓ qBittorrent installed": "✓ qBittorrent geïnstalleerd",
    "Install qBittorrent": "qBittorrent installeren",
    "Get qBittorrent": "qBittorrent downloaden",
    "Set up qBittorrent for AirGrabber (no pop-up for each download)":
        "qBittorrent instellen voor AirGrabber (geen pop-up per download)",
    "Setting up qBittorrent…": "qBittorrent instellen…",
    "Close qBittorrent to finish: AirGrabber sets it up as soon as it's closed.":
        "Sluit qBittorrent om af te ronden: AirGrabber stelt het in zodra het dicht is.",
    "Couldn't change qBittorrent's settings.": "De instellingen van qBittorrent konden niet worden aangepast.",
    "✓ qBittorrent is installed and ready": "✓ qBittorrent is geïnstalleerd en klaar",
    "Try again": "Opnieuw proberen",
    "Windows' app installer (winget) isn't on this PC. Get qBittorrent from its website.":
        "Het installatieprogramma van Windows (winget) staat niet op deze pc. Download qBittorrent van de website.",
    "Windows couldn't download it. Check your internet connection, then try again.":
        "Windows kon het niet downloaden. Controleer je internetverbinding en probeer het opnieuw.",
    "Windows asked for permission and didn't get it. Try again and choose Yes.":
        "Windows vroeg om toestemming en kreeg die niet. Probeer opnieuw en kies Ja.",
    "Another installation is still running. Wait until it's done, then try again.":
        "Er loopt nog een andere installatie. Wacht tot die klaar is en probeer het dan opnieuw.",
    "The disk is full. Make some room, then try again.":
        "De schijf is vol. Maak wat ruimte vrij en probeer het opnieuw.",
    "This PC's settings don't allow installing programs. Ask whoever manages it.":
        "De instellingen van deze pc staan installeren niet toe. Vraag het aan wie de pc beheert.",
    "Windows needs a restart first. Restart the PC, then try again.":
        "Windows moet eerst opnieuw opstarten. Start de pc opnieuw op en probeer het dan nog eens.",
    "Windows doesn't open torrents with qBittorrent yet.": "Windows opent torrents nog niet met qBittorrent.",
    "Open Default apps": "Standaard-apps openen",
    "In Default apps, choose qBittorrent for .torrent and MAGNET, then click Try again.":
        "Kies in Standaard-apps qBittorrent voor .torrent en MAGNET en klik dan op Opnieuw proberen.",
    "Try again, or get qBittorrent from its website and install it yourself.":
        "Probeer opnieuw, of download qBittorrent van de website en installeer het zelf.",
    # app/ui/torrent_app_status.py: AirGrabber's look in qBittorrent
    "AirGrabber look in qBittorrent": "AirGrabber-uiterlijk in qBittorrent",
    "qBittorrent in AirGrabber's colours, light or dark like Windows (qBittorrent 5). AirGrabber changes it while qBittorrent is closed.":
        "qBittorrent in de kleuren van AirGrabber, licht of donker zoals Windows (qBittorrent 5). AirGrabber past het aan terwijl qBittorrent dicht is.",
    "Close qBittorrent to finish: AirGrabber changes its look as soon as it's closed.":
        "Sluit qBittorrent om af te ronden: AirGrabber past het uiterlijk aan zodra het dicht is.",
    # app/ui/tmdb_key_guide.py
    "Movies and Discover": "Films en Ontdekken",
    "These pages need a free key from The Movie Database. It takes about two minutes.":
        "Deze pagina's hebben een gratis sleutel van The Movie Database nodig. Dat duurt ongeveer twee minuten.",
    "✓ The key works": "✓ De sleutel werkt",
    "That key didn't work. Check that you copied the \"API Key\" (not the long token).":
        "Die sleutel werkt niet. Kijk na of je de \"API Key\" hebt gekopieerd (niet het lange token).",
    "Couldn't reach The Movie Database. Check your internet connection and try again.":
        "The Movie Database is niet bereikbaar. Controleer je internetverbinding en probeer opnieuw.",
    "Create a free account, or sign in if you already have one":
        "Maak een gratis account aan, of log in als je er al een hebt",
    "Sign up or sign in": "Registreren of inloggen",
    "Ask for an API key": "Vraag een API-sleutel aan",
    "Choose \"Developer\"; the app details can be anything":
        "Kies \"Developer\"; de app-gegevens mogen van alles zijn",
    "Open API page": "API-pagina openen",
    "Copy the \"API Key\" and paste it below": "Kopieer de \"API Key\" en plak hem hieronder",
    "TMDB API key": "TMDB-API-sleutel",
    # app/ui/card_scale.py
    "Card size": "Kaartgrootte",
    "How big the cards are on the calendar, Movies, Discover, My shows and in search results. Smaller cards fit more on the screen.":
        "Hoe groot de kaarten zijn in de kalender, Films, Ontdekken, Mijn series en de zoekresultaten. Met kleinere kaarten past er meer op het scherm.",
    # app/ui/spotlight_band.py
    "Downloads": "Downloads",
    # app/ui/spotlight.py
    "Trending": "Populair",
    "New to stream": "Net digitaal uit",
    "Tonight": "Vanavond",
    "Tomorrow": "Morgen",
    "{show} — {code} “{name}”": "{show} — {code} ‘{name}’",
    "{n} episode today": "{n} aflevering vandaag",
    "{n} episodes today": "{n} afleveringen vandaag",
    "{n} episode in the next 7 days": "{n} aflevering in de komende 7 dagen",
    "{n} episodes in the next 7 days": "{n} afleveringen in de komende 7 dagen",
    # app/ui/import_dialog.py
    "Show names": "Namen van series",
    "From airdates.tv": "Van airdates.tv",
    "Import Shows": "Series importeren",
    "Paste show names or TVMaze IDs, one per line:":
        "Plak namen van series of TVMaze-ID's, één per regel:",
    "Import": "Importeren",
    "Enter at least one show.": "Vul minstens één serie in.",
    # app/ui/whats_new_dialog.py
    "OK": "OK",
    "Also new": "Ook nieuw",
    # app/ui/borderless.py: the pop-ups' round ✕
    "Close (Esc)": "Sluiten (Esc)",
    "Close": "Sluiten",
    # app/ui/watchlist_button.py
    "+ Watchlist": "+ Kijklijst",
    "✓ On watchlist": "✓ Op kijklijst",
    "Add to your watchlist": "Op je kijklijst zetten",
    "On your watchlist. Click to take it off.": "Staat op je kijklijst. Klik om het eraf te halen.",
    # app/ui/media_cards.py
    "{minutes}m": "{minutes} min",
    "{hours}h {minutes}m": "{hours} u {minutes} min",
    "{hours}h": "{hours} u",
    "Search / Grab": "Zoeken / Downloaden",
    "Digital {date}": "Digitaal {date}",
    "Not Released": "Nog niet uit",
    "Finding…": "Zoeken…",
    # app/ui/views/movie_view.py
    "Hides the films you have in Plex (your watchlist always stays)":
        "Verbergt de films die je in Plex hebt (je kijklijst blijft altijd staan)",
    "Hides the films you have in your library (your watchlist always stays)":
        "Verbergt de films die je in je bibliotheek hebt (je kijklijst blijft altijd staan)",
    "You already have every film here.": "Je hebt alle films hier al.",
    "Movie Discovery": "Films ontdekken",
    "↻ Refresh": "↻ Vernieuwen",
    "Just Dropped (Digital)": "Net uit (digitaal)",
    "Trending Movies": "Populaire films",
    "Upcoming Digital": "Binnenkort digitaal",
    # app/ui/views/shelves.py
    "TMDB API key needed": "TMDB-API-sleutel nodig",
    "Add your TMDB API key in ⚙ Settings to see trending, airing and upcoming titles.":
        "Vul je TMDB-API-sleutel in bij ⚙ Instellingen om populaire, lopende en komende titels te zien.",
    "Open Settings": "Instellingen openen",
    "TMDB rejected the API key": "TMDB weigert de API-sleutel",
    "Check the key in ⚙ Settings.": "Kijk de sleutel na bij ⚙ Instellingen.",
    "Couldn't reach TMDB": "TMDB is niet bereikbaar",
    "Retry": "Opnieuw proberen",
    "Couldn't load {title} right now.": "{title} kon nu niet geladen worden.",
    # app/ui/views/discover_view.py
    "Hides the shows you already follow": "Verbergt de series die je al volgt",
    "You already follow every show here.": "Je volgt alle series hier al.",
    "Trending This Week": "Populair deze week",
    "Currently Airing": "Nu op tv",
    "Upcoming Premieres": "Binnenkort nieuw",
    "{name} isn't on TVMaze yet": "{name} staat nog niet op TVMaze",
    "Couldn't track {name}: {error}": "Kon {name} niet volgen: {error}",
    "Now tracking {name}": "Je volgt nu {name}",
    # app/ui/shelf_filter.py
    "Action": "Actie",
    "Comedy": "Komedie",
    "Drama": "Drama",
    "Animation": "Animatie",
    "Documentary": "Documentaire",
    "Kids & Family": "Kids & familie",
    "Crime": "Misdaad",
    "Sci-Fi & Fantasy": "Sci-fi & fantasy",
    "Horror": "Horror",
    "All": "Alles",
    "Hide what I already have": "Verberg wat ik al heb",
    "Hide shows I follow": "Verberg series die ik volg",
    "Nothing new in {genre} here right now. Pick another genre or {all}.":
        "Hier staat nu niets nieuws in {genre}. Kies een ander genre of {all}.",
    "Nothing in {genre} here right now. Pick another genre or {all}.":
        "Hier staat nu niets in {genre}. Kies een ander genre of {all}.",
    # app/ui/download_control.py
    "⬇ Download": "⬇ Download",
    "Choose a download yourself": "Kies zelf een download",
    "Right-click to choose a download yourself": "Rechtsklik om zelf een download te kiezen",
    "Download": "Downloaden",
    "Finding the best one…": "De beste zoeken…",
    "Queued": "In de wachtrij",
    "No season pack found; the episodes are queued.":
        "Geen seizoenspakket gevonden; de afleveringen staan in de wachtrij.",
    "Something went wrong with {label} ({error})": "Er ging iets mis met {label} ({error})",
    "⬇ Whole season": "⬇ Hele seizoen",
    "Download the whole season in one go (a season pack). Without one, the episodes you still need are queued one by one.":
        "Download het hele seizoen in één keer (een seizoenspakket). Is er geen, dan komen de afleveringen die je nog nodig hebt een voor een in de wachtrij.",
    "⬇ All missing ({n})": "⬇ Alles wat ontbreekt ({n})",
    "Download this season's missing episodes":
        "Download de ontbrekende afleveringen van dit seizoen",
    "Waiting ({n})": "Wachtend ({n})",
    "Remove from the queue": "Uit de wachtrij halen",
    "Couldn't find automatically": "Niet automatisch gevonden",
    "Last searched {when}": "Laatst gezocht {when}",
    "Searches for it now, and the automatic downloads look for it again":
        "Zoekt er nu naar, en de automatische downloads zoeken er weer naar",
    "Pick a download yourself": "Kies zelf een download",
    "Show": "Tonen",
    "✓ Opened": "✓ Geopend",
    "✓ Saved": "✓ Bewaard",
    "✓ Sent": "✓ Verstuurd",
    "smaller files (1080p x265)": "kleinere bestanden (1080p x265)",
    "any quality": "elke kwaliteit",
    "at least {size} GB": "minstens {size} GB",
    "up to {size} GB": "tot {size} GB",
    "Looks for {quality}": "Zoekt {quality}",
    "Picked {what}": "Gekozen: {what}",
    "No good download found for {label}. Choose one yourself.":
        "Geen goede download gevonden voor {label}. Kies er zelf een.",
    "{label} was already downloaded": "{label} was al gedownload",
    "{label} is already on the Downloads page": "{label} staat al op de Downloads-pagina",
    "{n} seeder": "{n} seeder",
    "{n} seeders": "{n} seeders",
    # app/ui/missing_control.py
    "⬇ Download missing": "⬇ Ontbrekende downloaden",
    "Finding missing episodes…": "Ontbrekende afleveringen zoeken…",
    "Starting…": "Starten…",
    "Couldn't download": "Downloaden mislukt",
    "Nothing missing": "Niets ontbreekt",
    "Missing": "Ontbreekt",
    "In Plex": "In Plex",
    "In your library": "In je bibliotheek",
    "Text size": "Tekstgrootte",
    "Every text in AirGrabber a little larger, apart from Windows' own scaling.":
        "Alle tekst in AirGrabber iets groter, los van de schaal van Windows zelf.",
    "Normal": "Normaal",
    "Larger": "Groter",
    "Nothing airs today": "Vandaag wordt er niets uitgezonden",
    "Today: {episodes}": "Vandaag: {episodes}",
    "+{n} more": "+{n} meer",
    "Downloading {n} · {percent}%": "{n} aan het downloaden · {percent}%",
    "Downloading {n}": "{n} aan het downloaden",
    "Pause automatic downloads": "Automatische downloads pauzeren",
    "For {n} hours": "{n} uur",
    "Until tomorrow": "Tot morgen",
    "Resume automatic downloads (paused until {time})": "Automatische downloads hervatten (gepauzeerd tot {time})",
    "Because you follow {name}": "Omdat je {name} volgt",
    "Wait after an episode airs": "Wachten nadat een aflevering is uitgezonden",
    "Automatic downloads wait this long, so good releases can turn up. The first ones are more often fakes.":
        "Automatische downloads wachten zo lang, zodat er goede releases kunnen verschijnen. De eerste zijn vaker nep.",
    "{n} h": "{n} u",
    "Clear recent searches": "Recente zoekopdrachten wissen",
    "Search settings": "Instellingen zoeken",
    "Nothing found": "Niets gevonden",
    "Following {name} again": "Je volgt {name} weer",
    "Couldn't bring {name} back": "Kon {name} niet terugzetten",
    "{had} of {total}": "{had} van {total}",
    "{n} in Plex": "{n} in Plex",
    "{n} in your library": "{n} in je bibliotheek",
    "{n} downloaded": "{n} gedownload",
    "{n} not downloaded": "{n} niet gedownload",
    "Coming up": "Binnenkort",
    "{n} file waiting": "{n} bestand wacht",
    "{n} files waiting": "{n} bestanden wachten",
    "This download holds a program ({suffix}) instead of just a video, so it wasn't started.":
        "Deze download bevat een programma ({suffix}) in plaats van alleen een video, dus hij is niet gestart.",
    "This download was caught holding a program instead of just a video before, so it wasn't started.":
        "Deze download bleek eerder een programma te bevatten in plaats van alleen een video, dus hij is niet gestart.",
    # app/services/program_guard.py: a magnet's download that held a program, removed
    "Removed {title}": "{title} verwijderd",
    "It was a program, not a video.": "Het was een programma, geen video.",
    "AirGrabber is fetching another release.": "AirGrabber haalt een andere release.",
    "The file {name} may still be in your downloads folder: don't open it, delete it.":
        "Het bestand {name} staat misschien nog in je downloadmap: open het niet, verwijder het.",
    "A download": "Een download",
    "Download Station on {host} doesn't say which files a download holds.":
        "Download Station op {host} zegt niet welke bestanden een download bevat.",
    "AirGrabber can't read the files of {program}'s downloads.":
        "AirGrabber kan de bestanden van de downloads van {program} niet lezen.",
    "✓ In Plex": "✓ In Plex",
    "✓ Downloaded": "✓ Gedownload",
    "✓ downloaded": "✓ gedownload",
    "This episode is in your Plex.": "Deze aflevering staat in je Plex.",
    "Downloaded by AirGrabber. Plex doesn't have it yet.":
        "Gedownload door AirGrabber. Plex heeft hem nog niet.",
    "Downloaded. Plex doesn't have it yet.": "Gedownload. Plex heeft hem nog niet.",
    "✓ In your library": "✓ In je bibliotheek",
    "This episode is in your library.": "Deze aflevering staat in je bibliotheek.",
    "Downloaded by AirGrabber. It isn't in your library yet.":
        "Gedownload door AirGrabber. Hij staat nog niet in je bibliotheek.",
    "Syncing with Plex…": "Synchroniseren met Plex…",
    "More options": "Meer opties",
    "{n} missing": "{n} ontbrekend",
    "{n} in your folders": "{n} in je mappen",
    "{n} left your folders": "{n} uit je mappen verdwenen",
    "Downloading {index} of {total}…": "{index} van {total} downloaden…",
    "Getting {index} of {total}…": "{index} van {total} halen…",
    "{index} of {total}…": "{index} van {total}…",
    "✓ {got} downloaded · stopped": "✓ {got} gedownload · gestopt",
    "✓ {got} · stopped": "✓ {got} · gestopt",
    "Stopped": "Gestopt",
    "Failed": "Mislukt",
    "✓ {got} downloaded · {missed} not found yet":
        "✓ {got} gedownload · {missed} nog niet gevonden",
    "✓ {got} downloaded · {missed} not found": "✓ {got} gedownload · {missed} niet gevonden",
    "✓ {got} · {missed} not found": "✓ {got} · {missed} niet gevonden",
    "✓ {got} downloaded": "✓ {got} gedownload",
    "{missed} not found yet": "{missed} nog niet gevonden",
    "Not found yet": "Nog niet gevonden",
    "{got} downloaded": "{got} gedownload",
    "{n} more missing: download missing again for those":
        "nog {n} ontbrekend: kies nog eens Ontbrekende downloaden voor die",
    "stopped: {error}": "gestopt: {error}",
    "nothing missing": "niets ontbreekt",
    "{n} episode": "{n} aflevering",
    "{n} episodes": "{n} afleveringen",
    # app/ui/poster_card.py
    "✓ Following": "✓ Gevolgd",
    "+ Follow": "+ Volgen",
    "Not on TVMaze": "Niet op TVMaze",
    # app/ui/cards.py
    "Auto": "Auto",
    "Auto-download: new episodes of this show download by themselves, about 2 hours after they air.":
        "Automatisch downloaden: nieuwe afleveringen van deze serie downloaden vanzelf, ongeveer 2 uur na de uitzending.",
    "Auto-download new episodes": "Nieuwe afleveringen automatisch downloaden",
    "⬇ Missing ({n})": "⬇ Ontbrekend ({n})",
    "Open on IMDb": "Openen op IMDb",
    "Remove show…": "Serie verwijderen…",
    "Next: {code} · {when}": "Volgende: {code} · {when}",
    "Adding…": "Toevoegen…",
    # app/ui/calendar_cards.py
    "Not aired": "Niet uitgezonden",
    "More about this show": "Meer over deze serie",
    "Not downloaded yet": "Nog niet gedownload",
    "Not downloaded": "Niet gedownload",
    "Aired, but not in Plex and not downloaded yet.":
        "Uitgezonden, maar nog niet in Plex en nog niet gedownload.",
    "Aired, but not in your library and not downloaded yet.":
        "Uitgezonden, maar nog niet in je bibliotheek en nog niet gedownload.",
    "Nothing good enough was found. Choose a download yourself.":
        "Er is niets goed genoeg gevonden. Kies zelf een download.",
    "Suggested: {name}": "Suggestie: {name}",
    "Back to today": "Terug naar vandaag",
    "All services": "Alle diensten",
    "Nothing from {service} here right now. Pick another service or {all}.":
        "Nu niets van {service} hier. Kies een andere dienst of {all}.",
    # app/ui/calendar_stack.py
    "⬇ Download all ({n})": "⬇ Alle downloaden ({n})",
    "⬇ Download ({n})": "⬇ Download ({n})",
    "⬇ All ({n})": "⬇ Alle ({n})",
    "not aired": "niet uitgezonden",
    "✓ in Plex": "✓ in Plex",
    "✓ in your library": "✓ in je bibliotheek",
    "still needed": "nog nodig",
    # app/ui/watchlist_cards.py
    "📌 My watchlist": "📌 Mijn kijklijst",
    "Download when it's out": "Downloaden zodra uit",
    "Out now": "Nu uit",
    "Waiting for a good release": "Wacht op een goede release",
    "Release date unknown": "Releasedatum onbekend",
    "{n} film": "{n} film",
    "{n} films": "{n} films",
    "just now": "net",
    "{n} min ago": "{n} min geleden",
    "{n} h ago": "{n} u geleden",
    "{n} day ago": "{n} dag geleden",
    "{n} days ago": "{n} dagen geleden",
    "Out to download on {date}": "Te downloaden vanaf {date}",
    "~{date}": "~{date}",
    "Not out yet": "Nog niet uit",
    "Remove from watchlist": "Van je kijklijst halen",
    "Downloaded {date}": "Gedownload {date}",
    "⬇ Again": "⬇ Opnieuw",
    "In cinemas from {date}; not out to download yet": "In de bioscoop vanaf {date}; nog niet te downloaden",
    "Expected to download around {date}, about 2 months after the cinema ({cinema})":
        "Verwacht te downloaden rond {date}, zo'n 2 maanden na de bioscoop ({cinema})",
    "No good release found in {days} days": "Geen goede release gevonden in {days} dagen",
    "{status} (searched {ago})": "{status} ({ago} gezocht)",
    # app/ui/search.py
    "Search Results: {query}": "Zoekresultaten: {query}",
    "📺 TV Shows": "📺 Series",
    "🎬 Movies": "🎬 Films",
    "Couldn't reach TVMaze: {error}": "TVMaze is niet bereikbaar: {error}",
    "No TV shows found.": "Geen series gevonden.",
    "No movies found.": "Geen films gevonden.",
    "Add a TMDB API key in ⚙ Settings to search movies.":
        "Vul een TMDB-API-sleutel in bij ⚙ Instellingen om films te zoeken.",
    "TMDB rejected the API key — check it in ⚙ Settings.":
        "TMDB weigert de API-sleutel — kijk hem na bij ⚙ Instellingen.",
    "Couldn't reach TMDB: {error}": "TMDB is niet bereikbaar: {error}",
    # app/ui/show_details.py
    "More": "Meer",
    "Couldn't find this show on TVMaze": "Deze serie staat niet op TVMaze",
    "No episodes listed yet.": "Nog geen afleveringen bekend.",
    "TBA": "Nog onbekend",
    "Running": "Loopt",
    "Ended": "Afgelopen",
    "To Be Determined": "Nog onzeker",
    "In Development": "In ontwikkeling",
    "Next: {code}": "Volgende: {code}",
    "Special": "Special",
    "Couldn't load the episodes: {error}": "Kon de afleveringen niet laden: {error}",
    "Season {n}": "Seizoen {n}",
    "Could not switch automatic downloads on for {name}":
        "Kon automatisch downloaden niet aanzetten voor {name}",
    "Could not switch automatic downloads off for {name}":
        "Kon automatisch downloaden niet uitzetten voor {name}",
    "Opening {name}…": "{name} openen…",
    "Couldn't open {name}: {error}": "Kon {name} niet openen: {error}",
    "{n} season": "{n} seizoen",
    "{n} seasons": "{n} seizoenen",
    "Adult": "Volwassenen",
    "Adventure": "Avontuur",
    "Anime": "Anime",
    "Children": "Kinderen",
    "DIY": "Doe-het-zelf",
    "Espionage": "Spionage",
    "Family": "Familie",
    "Fantasy": "Fantasy",
    "Food": "Eten",
    "History": "Geschiedenis",
    "Legal": "Juridisch",
    "Medical": "Medisch",
    "Music": "Muziek",
    "Mystery": "Mysterie",
    "Nature": "Natuur",
    "Romance": "Romantiek",
    "Science fiction": "Sciencefiction",
    "Sports": "Sport",
    "Supernatural": "Bovennatuurlijk",
    "Thriller": "Thriller",
    "Travel": "Reizen",
    "War": "Oorlog",
    "Western": "Western",
    # 2.0.7: app/ui/show_details.py (new episodes, when one airs)
    "New · aired today": "Nieuw · vandaag",
    "New · aired yesterday": "Nieuw · gisteren",
    "New": "Nieuw",
    "Aired less than a day ago: a release usually turns up within hours. It counts as missing after a day.":
        "Minder dan een dag geleden uitgezonden: meestal is er binnen enkele uren een release. Na een dag telt hij als ontbrekend.",
    "airs today": "vandaag op tv",
    "airs tomorrow": "morgen op tv",
    "airs in {n} day": "over {n} dag op tv",
    "airs in {n} days": "over {n} dagen op tv",
    # 2.0.7: app/ui/calendar_stack.py
    "new": "nieuw",
    # 2.0.7: app/ui/row_actions.py
    "⬇ Auto": "⬇ Auto",
    "Download automatically: AirGrabber picks the best release":
        "Automatisch downloaden: AirGrabber kiest de beste release",
    "☰ Choose…": "☰ Kiezen…",
    "Choose a release yourself from the search results": "Kies zelf een release uit de zoekresultaten",
    "⬇ Download again automatically": "⬇ Automatisch opnieuw downloaden",
    "☰ Choose a release…": "☰ Zelf een release kiezen…",
    "No good release found": "Geen goede release gevonden",
    "None found": "Niets gevonden",
    # 2.0.7: app/ui/views/downloads_view.py (filter, Clear finished, the ⋯ menu)
    "✓ Clear finished": "✓ Voltooide wissen",
    "Takes finished downloads, and ones your torrent program no longer has, off this list. Your files and AirGrabber's history stay.":
        "Haalt voltooide downloads, en downloads die je torrentprogramma niet meer heeft, van deze lijst. Je bestanden en de geschiedenis van AirGrabber blijven.",
    "Nothing here right now.": "Hier staat nu niets.",
    "Open the folder": "Map openen",
    "Download again…": "Opnieuw downloaden…",
    "Remove from list": "Van de lijst halen",
    "Only takes it off this list. Your files stay where they are.":
        "Haalt hem alleen van deze lijst. Je bestanden blijven waar ze zijn.",
    "Not found in the folder where finished downloads end up":
        "Niet gevonden in de map waar voltooide downloads terechtkomen",
    "The folder where finished downloads end up can't be reached":
        "De map waar voltooide downloads terechtkomen is niet bereikbaar",
    "AirGrabber doesn't know this show any more": "AirGrabber kent deze serie niet meer",
    "Finished": "Voltooid",
    "Problems": "Problemen",
    # 3.0.2: app/ui/views/downloads_view.py (in sync with the torrent program)
    "✓ Clear finished…": "✓ Voltooide wissen…",
    "Removes finished downloads from {program} and from this list. Their files stay where they are.":
        "Haalt voltooide downloads weg uit {program} en van deze lijst. Hun bestanden blijven waar ze zijn.",
    "Live from {program} · {n} download": "Live uit {program} · {n} download",
    "Live from {program} · {n} downloads": "Live uit {program} · {n} downloads",
    "sent by AirGrabber": "verstuurd door AirGrabber",
    "Added in {program}": "Toegevoegd in {program}",
    "Recognised as {name}": "Herkend als {name}",
    "⏸ Pause": "⏸ Pauzeren",
    "▶ Resume": "▶ Hervatten",
    "🗑 Remove from {program}…": "🗑 Weghalen uit {program}…",
    "Remove from {program}?": "Weghalen uit {program}?",
    "{name} is removed from {program} and from this list. What it downloaded so far stays on the NAS.":
        "{name} wordt weggehaald uit {program} en van deze lijst. Wat al gedownload is, blijft op de NAS.",
    "{name} is removed from {program} and from this list. What it downloaded so far stays on this PC.":
        "{name} wordt weggehaald uit {program} en van deze lijst. Wat al gedownload is, blijft op deze pc.",
    "{name} is removed from {program} and from this list. Its unfinished download is removed too; finished files stay.":
        "{name} wordt weggehaald uit {program} en van deze lijst. De onvoltooide download gaat ook weg; voltooide bestanden blijven.",
    "Clear finished downloads?": "Voltooide downloads wissen?",
    "{n} finished download is removed from {program} and from this list. Its files stay where they are.":
        "{n} voltooide download wordt weggehaald uit {program} en van deze lijst. De bestanden blijven waar ze zijn.",
    "{n} finished downloads are removed from {program} and from this list. Their files stay where they are.":
        "{n} voltooide downloads worden weggehaald uit {program} en van deze lijst. De bestanden blijven waar ze zijn.",
    "Clear {n}": "{n} wissen",
    "Paused at {percent} %": "Gepauzeerd op {percent} %",
    "✓ Finished": "✓ Voltooid",
    "Waiting for {program} to pick it up…": "Wacht tot {program} hem oppakt…",
    "{program} never picked this up": "{program} heeft deze nooit opgepakt",
    # 2.0.7: app/ui/main_window.py
    "Couldn't look up {title} on TMDB": "Kon {title} niet opzoeken bij TMDB",
    # app/ui/trailer.py (the trailer player's Fill toggle)
    "Fill the window": "Venster vullen",
    "Show the whole picture": "Hele beeld tonen",
    # app/ui/title_info.py
    "Watch trailer": "Trailer bekijken",
    "Season {n} trailer": "Trailer seizoen {n}",
    "Opening trailer…": "Trailer openen…",
    "Add a TMDB key in Settings for posters, trailers and cast":
        "Vul een TMDB-sleutel in bij Instellingen voor posters, trailers en de cast",
    "Rumoured": "Gerucht",
    "Planned": "Gepland",
    "In production": "In productie",
    "Post-production": "In postproductie",
    "Cancelled": "Geannuleerd",
    "Out digitally since {date}": "Digitaal uit sinds {date}",
    "Out digitally on {date}": "Digitaal uit op {date}",
    "Episodes": "Afleveringen",
    "Cast": "Cast",
    "← Episodes": "← Afleveringen",
    "Click ☰ Choose… on an episode to see its releases here.":
        "Klik op ☰ Kiezen… bij een aflevering om de releases hier te zien.",
    "Releases · {code}": "Releases · {code}",
    # app/ui/tray.py
    "Open AirGrabber": "AirGrabber openen",
    "Open MediaForge": "MediaForge openen",
    "Check for new episodes now": "Nu naar nieuwe afleveringen kijken",
    "Quit": "Afsluiten",
    "AirGrabber keeps running": "AirGrabber blijft actief",
    "It's in the tray next to the clock (click ^ if you don't see it), so new episodes still download. Right-click its icon and choose Quit to close it completely.":
        "Het staat in het systeemvak naast de klok (klik op ^ als je het niet ziet), zodat nieuwe afleveringen nog steeds downloaden. Klik met de rechtermuisknop op het icoon en kies Afsluiten om het helemaal te sluiten.",
    "Got it": "Begrepen",
    # app/ui/welcome_dialog.py
    "Already follow shows on airdates.tv?": "Volg je al series op airdates.tv?",
    "Bring your list over, so your calendar is ready right away.":
        "Neem je lijst mee, dan staat je kalender meteen klaar.",
    "Import from airdates.tv": "Importeren van airdates.tv",
    "Follow your favourite shows, see what's on each day, and download episodes and movies with one click.":
        "Volg je favoriete series, zie wat er elke dag op is, en download afleveringen en films met één klik.",
    "For a NAS or home server (Synology, qBittorrent, Transmission)":
        "Voor een NAS of thuisserver (Synology, qBittorrent, Transmission)",
    "Step {step} of {count}": "Stap {step} van {count}",
    "Back": "Terug",
    "Next": "Volgende",
    "Skip": "Overslaan",
    "Skip for now": "Nu overslaan",
    "Finish": "Klaar",
    "Welcome to {app}": "Welkom bij {app}",
    "Get started": "Aan de slag",
    "Yes, import my shows": "Ja, importeer mijn series",
    "No, I'll add shows myself": "Nee, ik voeg zelf series toe",
    "How do you want to download?": "Hoe wil je downloaden?",
    "You can change this later in Settings.": "Je kunt dit later nog wijzigen in Instellingen.",
    "Open in my torrent program": "Openen in mijn torrentprogramma",
    "Save to a folder": "In een map opslaan",
    "Choose folder…": "Map kiezen…",
    "You can skip this and do it later.": "Je kunt dit overslaan en later doen.",
    # app/ui/quick_setup.py
    "Make it yours": "Maak het van jou",
    "You can change all of this later in Settings.":
        "Je kunt dit allemaal later nog wijzigen in Instellingen.",
    "Look": "Uiterlijk",
    "Download quality": "Downloadkwaliteit",
    "Quick setup": "Snel instellen",
    "Like Windows": "Zoals Windows",
    "Restart AirGrabber to switch the accent colour":
        "Herstart AirGrabber om van accentkleur te wisselen",
    "Restart AirGrabber to switch the language and the accent colour":
        "Herstart AirGrabber om van taal en accentkleur te wisselen",
    # app/ui/palettes.py (the accent colours)
    "Slate": "Leisteen",
    "Ocean": "Oceaan",
    "Petrol": "Petrol",
    "Teal": "Groenblauw",
    "Sage": "Salie",
    "Indigo": "Indigo",
    "Plum": "Pruim",
    "Rose": "Roze",
    "Mocha": "Mokka",
    "Graphite": "Grafiet",
    "Smaller files": "Kleinere bestanden",
    "720p · saves space": "720p · spaart ruimte",
    "Recommended": "Aanbevolen",
    "1080p · Full HD": "1080p · Full HD",
    "Best picture": "Beste beeld",
    "2160p (4K) · big files": "2160p (4K) · grote bestanden",
    "Small": "Klein",
    "more on screen": "meer op het scherm",
    "Medium": "Middel",
    "Large": "Groot",
    "bigger posters": "grotere posters",
    # app/ui/card_preview.py
    "Your show": "Jouw serie",
    "{size} (now)": "{size} (nu)",
    # app/ui/airdates_import.py
    "Couldn't reach airdates.tv. Check your internet connection and try again.":
        "airdates.tv is niet bereikbaar. Controleer je internetverbinding en probeer opnieuw.",
    "Untick any that don't look right.": "Vink uit wat niet klopt.",
    "from \"{name}\"": "als \"{name}\"",
    "Found {found} of {n} show": "{found} van {n} serie gevonden",
    "Found {found} of {n} shows": "{found} van {n} series gevonden",
    "Couldn't find: {names}": "Niet gevonden: {names}",
    "airdates.tv didn't recognise {n} show": "airdates.tv herkende {n} serie niet",
    "airdates.tv didn't recognise {n} shows": "airdates.tv herkende {n} series niet",
    "{n} couldn't be looked up; try again later":
        "Opzoeken mislukt voor {n}; probeer later opnieuw",
    "Looking up {done} of {total}…": "{done} van {total} opzoeken…",
    "Importing {done} of {total}…": "{done} van {total} importeren…",
    "Import {n} show": "Importeer {n} serie",
    "Import {n} shows": "Importeer {n} series",
    "Imported {n} show": "{n} serie geïmporteerd",
    "Imported {n} shows": "{n} series geïmporteerd",
    "Couldn't import: {names} — try again later":
        "Niet geïmporteerd: {names} — probeer het later opnieuw",
    "Nothing to paste yet: copy the text on airdates.tv first.":
        "Nog niets om te plakken: kopieer eerst de tekst op airdates.tv.",
    "Paste": "Plakken",
    "Open airdates.tv in the browser you use for it":
        "Open airdates.tv in de browser die je ervoor gebruikt",
    "Open airdates.tv": "airdates.tv openen",
    "At the very bottom, click ": "Klik helemaal onderaan op ",
    "and copy the text": "en kopieer de tekst",
    "Paste it here": "Plak hem hier",
    "Find my shows": "Zoek mijn series",
    "{name} · already following": "{name} · volg je al",
    # app/ui/widgets.py: the right-click menu of text fields ("Paste" above)
    "Cut": "Knippen",
    "Copy": "Kopiëren",
    "Select all": "Alles selecteren",
    # app/ui/views/calendar_view.py
    "How many weeks to show": "Hoeveel weken je wilt zien",
    "Suggestions": "Suggesties",
    "Also show one popular episode a day from a show you don't follow yet. Click + Follow on it to start following that show.":
        "Toon ook elke dag een populaire aflevering van een serie die je nog niet volgt. Klik erop op + Volgen om die serie te volgen.",
    "Today": "Vandaag",
    "Previous week": "Vorige week",
    "Next week": "Volgende week",
    "Finding suggestions…": "Suggesties zoeken…",
    "Couldn't load suggestions": "Kon de suggesties niet laden",
    # app/ui/views/tracked_view.py
    "Tracked TV Shows": "Gevolgde series",
    "A–Z": "A–Z",
    "Next episode": "Volgende aflevering",
    "Recently downloaded": "Laatst gedownload",
    "Has missing": "Met ontbrekende",
    "Auto on": "Auto aan",
    "No shows.": "Geen series.",
    "No shows with missing episodes.": "Geen series met ontbrekende afleveringen.",
    "No shows with automatic downloads on.":
        "Geen series waarvoor automatisch downloaden aanstaat.",
    "No ended shows.": "Geen afgelopen series.",
    "Sort:": "Sorteer:",
    "Show:": "Toon:",
    "Remove ended shows…": "Afgelopen series verwijderen…",
    "{names} … and {n} more": "{names} … en nog {n}",
    "Added {n} show.": "{n} serie toegevoegd.",
    "Added {n} shows.": "{n} series toegevoegd.",
    "Already tracked: {n} ({names})": "Al gevolgd: {n} ({names})",
    "Not found: {names}": "Niet gevonden: {names}",
    "Failed (network): {names}": "Mislukt (netwerk): {names}",
    "Nothing to import.": "Niets te importeren.",
    "{title} ({shown} of {total})": "{title} ({shown} van {total})",
    "No tracked shows yet": "Je volgt nog geen series",
    "Search for a show at the top right, or use Import Shows to paste a list.":
        "Zoek rechtsboven een serie, of gebruik Series importeren om een lijst te plakken.",
    "Removed {name}": "{name} verwijderd",
    "Removed {n} ended show": "{n} afgelopen serie verwijderd",
    "Removed {n} ended shows": "{n} afgelopen series verwijderd",
    "No ended shows to remove": "Geen afgelopen series om te verwijderen",
    "Importing shows… {done}/{total}": "Series importeren… {done}/{total}",
    "Import failed: {error}": "Importeren mislukt: {error}",
    "Import finished": "Importeren klaar",
    "Import complete": "Importeren voltooid",
    # app/ui/views/downloads_view.py
    "No downloads yet": "Nog geen downloads",
    "Episodes and films you download show up here for 30 days.":
        "Afleveringen en films die je downloadt, staan hier 30 dagen.",
    "Checking the torrent program…": "Even kijken bij het torrentprogramma…",
    "Downloading {percent} %": "Downloaden {percent} %",
    "under a minute left": "nog minder dan een minuut",
    "{n} min left": "nog {n} min",
    "{hours} h {minutes} min left": "nog {hours} u {minutes} min",
    "{hours} h left": "nog {hours} u",
    "{n} day left": "nog {n} dag",
    "{n} days left": "nog {n} dagen",
    "Waiting": "Wacht",
    "Problem in {program}": "Probleem in {program}",
    "Problem": "Probleem",
    "Not found": "Niet gevonden",
    "Status unknown": "Status onbekend",
    "Sent to your torrent program": "Naar je torrentprogramma gestuurd",
    "Saved to folder": "In map opgeslagen",
    "Opened in {program}": "Geopend in {program}",
    "Today {time}": "Vandaag {time}",
    "Yesterday {time}": "Gisteren {time}",
    "Your NAS is almost full: {size} free": "Je NAS is bijna vol: nog {size} vrij",
    "Your download drive is almost full: {size} free":
        "Je downloadschijf is bijna vol: nog {size} vrij",
    # app/ui/release_panel.py
    "ANY": "ALLES",
    "Downloading…": "Downloaden…",
    "Click a release above to select it": "Klik hierboven op een release om hem te kiezen",
    "Name": "Naam",
    "Size": "Grootte",
    "Seeds": "Seeds",
    "Leech": "Leech",
    "Source": "Bron",
    "Age": "Ouderdom",
    "Open this site's search in your browser": "De zoekpagina van deze site openen in je browser",
    "{n}m": "{n}m",
    "{n}h": "{n}u",
    "{n}d": "{n}d",
    "{n}y": "{n}j",
    "failed": "mislukt",
    "Searching indexers…": "Bronnen doorzoeken…",
    "Searching indexers for Season {season} pack…":
        "Bronnen doorzoeken naar volledig seizoen {season}…",
    "Searching indexers for {code}…": "Bronnen doorzoeken naar {code}…",
    "{n} hidden by name/episode matching or your filters — Hide":
        "{n} verborgen door de naam-/afleveringscontrole of je filters — Verbergen",
    "{n} hidden by name/episode matching or your filters — Show":
        "{n} verborgen door de naam-/afleveringscontrole of je filters — Tonen",
    "✎ Fix Match": "✎ Koppeling herstellen",
    "SEASON": "SEIZOEN",
    "EPISODE": "AFLEVERING",
    "VERSION": "VERSIE",
    "Releases": "Releases",
    "Selected": "Gekozen",
    "Now tracking {name} (TVMaze {id})": "Je volgt nu {name} (TVMaze {id})",
    "“{answer}” is not a TVMaze ID (a number).": "“{answer}” is geen TVMaze-ID (een getal).",
    "Fetching TVMaze show {id}…": "TVMaze-serie {id} ophalen…",
    "TVMaze has no show with ID {id}.": "TVMaze heeft geen serie met ID {id}.",
    "Couldn't fetch TVMaze show {id}: {error}": "Kon TVMaze-serie {id} niet ophalen: {error}",
    "Enter the correct TVMaze ID for this show:": "Vul de juiste TVMaze-ID voor deze serie in:",
    "Fix Match": "Koppeling herstellen",
    "Pack": "Alles",
    "Searching… {n} found": "Zoeken… {n} gevonden",
    "Releases ({n})": "Releases ({n})",
    "No matching releases found.": "Geen passende releases gevonden.",
    "★ Recommended: {name}": "★ Aanbevolen: {name}",
    "fast": "snel",
    "slower": "trager",
    "may stall": "kan blijven hangen",
    "seeders unknown": "seeders onbekend",
    "most seeders": "meeste seeders",
    "lots of seeders": "veel seeders",
    "few seeders": "weinig seeders",
    "right size": "juiste grootte",
    "smaller than your size range": "kleiner dan je gekozen grootte",
    "bigger than your size range": "groter dan je gekozen grootte",
    "small size": "klein bestand",
    "normal size": "normale grootte",
    "large size": "groot bestand",
    "size unknown": "grootte onbekend",
    "your preferred group": "je favoriete releasegroep",
    "a group that worked for you before": "een groep die eerder goed werkte",
    "🚫 Wrong or fake? Block {group}…": "🚫 Fout of nep? {group} blokkeren…",
    "Block {group}?": "{group} blokkeren?",
    "Block": "Blokkeren",
    "Never use releases from": "Nooit releases gebruiken van",
    "Swap a stuck download after": "Vervang een vastgelopen download na",
    "When a download hasn't moved for this long, AirGrabber removes it from your torrent program "
    "and fetches the next best release.":
        "Als een download zo lang niet opschiet, haalt AirGrabber hem uit je torrentprogramma en "
        "haalt de op een na beste release.",
    "Never": "Nooit",
    "🧩 Find gaps in Plex…": "🧩 Gaten in Plex zoeken…",
    "🧩 Find gaps in your library…": "🧩 Gaten in je bibliotheek zoeken…",
    "Library": "Bibliotheek",
    "Shows": "Series",
    "Films": "Films",
    "Sort": "Sorteer",
    "Search your library…": "Zoek in je bibliotheek…",
    "Couldn't follow {name}: TVmaze doesn't know it": "Kon {name} niet volgen: TVmaze kent het niet",
    "Couldn't find {name} on TVmaze": "Kon {name} niet vinden op TVmaze",
    "Show more ({n})": "Meer tonen ({n})",
    "See more": "Meer tonen",
    "Couldn't load more of {title} right now.": "Meer van {title} kon nu niet geladen worden.",
    # app/ui/continue_watching.py, app/ui/views/library_view.py (Continue watching's menu)
    'Mark as watched': 'Markeren als gezien',
    'Remove from Continue watching': 'Uit Verder kijken halen',
    "That didn't work, so try again in a moment.": 'Dat lukte niet, probeer het zo nog eens.',
    'Continue watching: a click opens the title, ▶ plays it, and ⋯ marks it watched or takes it off the row.': 'Verder kijken: een klik opent de titel, ▶ speelt hem af, en ⋯ markeert hem als gezien of haalt hem uit de rij.',
    "Continue watching": "Verder kijken",
    "Nothing from Plex yet": "Nog niets uit Plex",
    "Nothing here with this search or filter.": "Niets gevonden met deze zoekopdracht of dit filter.",
    "Not followed": "Niet gevolgd",
    "With gaps": "Met gaten",
    "{n} gap": "{n} gat",
    "{n} gaps": "{n} gaten",
    "From Plex": "Uit Plex",
    "Recently added": "Recent toegevoegd",
    "Year": "Jaar",
    "4K": "4K",
    "From Plex · checked {time}": "Uit Plex · gecontroleerd om {time}",
    # "Show my library as: Two parts / One list" (the Library page and Settings → Pages)
    "Show my library as": "Toon mijn bibliotheek als",
    "Two parts": "Twee delen",
    "One list": "Eén lijst",
    "Two parts keeps Plex and your downloaded folders apart. One list shows them together, each title once.":
        "Twee delen houdt Plex en je gedownloade mappen apart. Eén lijst toont ze samen, elke titel één keer.",
    "In both": "In beide",
    "In Plex and in your folders": "In Plex en in je mappen",
    "From Plex and your folders": "Uit Plex en je mappen",
    "From Plex and your folders · checked {time}": "Uit Plex en je mappen · gecontroleerd om {time}",
    "Nothing from Plex or your folders yet": "Nog niets uit Plex of je mappen",
    "AirGrabber reads Plex every half hour and your folders every 6 hours; the ↻ above reads them at once.":
        "AirGrabber leest Plex elk half uur en je mappen elke 6 uur; ↻ hierboven leest ze meteen.",
    "From Sonarr": "Uit Sonarr",
    "AirGrabber follows every show your Sonarr has. Its API key is used once and never stored.":
        "AirGrabber volgt elke serie die je Sonarr heeft. De API-sleutel wordt één keer gebruikt en "
        "nooit bewaard.",
    "API key (Sonarr › Settings › General)": "API-sleutel (Sonarr › Settings › General)",
    "Import from Sonarr": "Importeren uit Sonarr",
    "Reading Sonarr…": "Sonarr lezen…",
    "Sonarr has no shows yet.": "Sonarr heeft nog geen series.",
    "Enter Sonarr's address, such as http://localhost:8989.":
        "Vul het adres van Sonarr in, zoals http://localhost:8989.",
    "Enter Sonarr's API key (Sonarr › Settings › General › API Key).":
        "Vul de API-sleutel van Sonarr in (Sonarr › Settings › General › API Key).",
    "Sonarr didn't accept that API key.": "Sonarr accepteerde die API-sleutel niet.",
    "That address doesn't answer like Sonarr does.": "Dat adres antwoordt niet zoals Sonarr.",
    "Couldn't reach Sonarr at that address.": "Sonarr was niet bereikbaar op dat adres.",
    "Gaps in Plex": "Gaten in Plex",
    "Episodes Plex doesn't have, in the seasons it has some of.":
        "Afleveringen die Plex niet heeft, in de seizoenen waarvan het er een paar heeft.",
    "No gaps: every season Plex has of your shows is complete.":
        "Geen gaten: elk seizoen van je series in Plex is compleet.",
    "Gaps in your library": "Gaten in je bibliotheek",
    "Episodes your library doesn't have, in the seasons it has some of.":
        "Afleveringen die niet in je bibliotheek staan, in de seizoenen waarvan er een paar in staan.",
    "No gaps: every season of your shows in your library is complete.":
        "Geen gaten: elk seizoen van je series in je bibliotheek is compleet.",
    "⬇ Download all {n}": "⬇ Alle {n} downloaden",
    "⬇ Download {n}": "⬇ {n} downloaden",
    "✓ Queued": "✓ In de wachtrij",
    "{n} on its way": "{n} onderweg",
    "{n} on their way": "{n} onderweg",
    "{title} stopped moving: AirGrabber is fetching another release":
        "{title} schoot niet meer op: AirGrabber haalt een andere release",
    "Release groups never shown or used. \"Wrong or fake?\" in a download's ⋯ menu adds one.":
        "Releasegroepen die nooit getoond of gebruikt worden. \"Fout of nep?\" in het ⋯-menu van "
        "een download voegt er een toe.",
    "Learned from the downloads you kept: {groups}": "Geleerd uit de downloads die je hield: {groups}",
    "a pack with this episode": "een bundel met deze aflevering",
    # app/services/downloads.py
    "No .torrent file is available for this release, and no torrent program on a NAS or another computer is set up in Settings to send its magnet link to.":
        "Er is geen .torrent-bestand voor deze release, en er is in Instellingen geen torrentprogramma op een NAS of andere computer ingesteld om de magnetlink naartoe te sturen.",
    "No .torrent file or magnet link is available for this release.":
        "Er is geen .torrent-bestand of magnetlink voor deze release.",
    "Saved {name}": "{name} opgeslagen",
    "Sent to {program}": "Naar {program} gestuurd",
    "Renamed → {folder}": "Hernoemd → {folder}",
    "Opened in your torrent program":"Geopend in je torrentprogramma",
    "No .torrent file is available for this release, and it has no magnet link to send to {program}.":
        "Er is geen .torrent-bestand voor deze release, en ook geen magnetlink om naar {program} te sturen.",
    "Couldn't open this release in {program}: {reason}":
        "Kon deze release niet openen in {program}: {reason}",
    "Can't write the .torrent file to {folder}: {reason}":
        "Kan het .torrent-bestand niet opslaan in {folder}: {reason}",
    "Can't write to the download folder {folder}: {reason}":
        "Kan niet schrijven in de downloadmap {folder}: {reason}",
    "Opening torrents is only supported on Windows": "Torrents openen kan alleen op Windows",
    "{program} isn't set up yet: enter its address, user name and password in Settings.":
        "{program} is nog niet ingesteld: vul het adres, de gebruikersnaam en het wachtwoord in bij Instellingen.",
    "{program} isn't set up yet: enter its address in Settings.":
        "{program} is nog niet ingesteld: vul het adres in bij Instellingen.",
    # app/services/remote.py
    "the configured address": "het ingestelde adres",
    "{program} at {host} didn't answer in time.": "{program} op {host} antwoordde niet op tijd.",
    "Certificate not trusted: {host} has a certificate this PC doesn't trust. Untick \"{setting}\" in Settings for a self-signed certificate.":
        "Certificaat niet vertrouwd: {host} heeft een certificaat dat deze pc niet vertrouwt. Vink \"{setting}\" uit in Instellingen voor een zelfondertekend certificaat.",
    "Couldn't make a secure connection to {host}. Use an http:// address unless {program} has HTTPS turned on.":
        "Kon geen beveiligde verbinding maken met {host}. Gebruik een http://-adres, tenzij HTTPS aanstaat in {program}.",
    "Couldn't reach {host}. Check the address in Settings and that {program} is on.":
        "{host} is niet bereikbaar. Controleer het adres in Instellingen en of {program} aanstaat.",
    "The connection to {program} at {host} failed ({error}).":
        "De verbinding met {program} op {host} is mislukt ({error}).",
    "{host} redirects to {target}: use that address in Settings.":
        "{host} verwijst door naar {target}: gebruik dat adres in Instellingen.",
    "{host} answered with a redirect: check the address in Settings.":
        "{host} antwoordde met een doorverwijzing: controleer het adres in Instellingen.",
    # app/services/synology.py
    "This DSM account uses 2-step verification, which AirGrabber can't sign in with. Use a DSM account without 2-step verification.":
        "Dit DSM-account gebruikt verificatie in 2 stappen, waarmee AirGrabber niet kan aanmelden. Gebruik een DSM-account zonder verificatie in 2 stappen.",
    "The DSM account's password has expired. Sign in to DSM to change it.":
        "Het wachtwoord van het DSM-account is verlopen. Meld je aan bij DSM om het te wijzigen.",
    "The NAS doesn't offer the Download Station API AirGrabber needs.":
        "De NAS biedt de Download Station-API niet aan die AirGrabber nodig heeft.",
    "The DSM session ended unexpectedly. Try again.":
        "De DSM-sessie is onverwacht beëindigd. Probeer opnieuw.",
    "DSM rejected the user name or password.": "DSM weigert de gebruikersnaam of het wachtwoord.",
    "This DSM account is disabled.": "Dit DSM-account is uitgeschakeld.",
    "This DSM account isn't allowed to sign in (permission denied).":
        "Dit DSM-account mag niet aanmelden (geen toestemming).",
    "The NAS has blocked this computer's IP address (DSM auto block).":
        "De NAS heeft het IP-adres van deze computer geblokkeerd (DSM automatisch blokkeren).",
    "The DSM account's password must be changed. Sign in to DSM to change it.":
        "Het wachtwoord van het DSM-account moet gewijzigd worden. Meld je aan bij DSM om het te wijzigen.",
    "This DSM account isn't allowed to use Download Station.":
        "Dit DSM-account mag Download Station niet gebruiken.",
    "its default folder": "de standaardmap",
    "Download Station has reached its maximum number of tasks.":
        "Download Station heeft het maximale aantal taken bereikt.",
    "Download Station isn't allowed to save to {where}.":
        "Download Station mag niet opslaan in {where}.",
    "The Download Station destination {where} doesn't exist.":
        "De Download Station-doelmap {where} bestaat niet.",
    "Download Station has no default destination folder. Set one in Download Station or in AirGrabber's settings.":
        "Download Station heeft geen standaard doelmap. Stel er een in bij Download Station of in de instellingen van AirGrabber.",
    "Download Station couldn't save to {where}.": "Download Station kon niet opslaan in {where}.",
    "{program} on DSM {version}": "{program} op DSM {version}",
    "No Synology DSM answered at {host}. Check the NAS address in Settings.":
        "Geen Synology DSM gevonden op {host}. Controleer het NAS-adres in Instellingen.",
    "Download Station isn't installed or isn't running on the NAS at {host}.":
        "Download Station is niet geïnstalleerd of draait niet op de NAS op {host}.",
    "DSM accepted the sign-in but returned no session.":
        "DSM aanvaardde de aanmelding maar gaf geen sessie terug.",
    "Download Station reported error {code}.": "Download Station meldde fout {code}.",
    "Download Station couldn't do that with this download.":
        "Download Station kon dat niet doen met deze download.",
    "Download Station no longer has this download.": "Download Station heeft deze download niet meer.",
    "Download Station can't do that with this download right now.":
        "Download Station kan dat nu niet doen met deze download.",
    "Download Station couldn't remove this download right now.":
        "Download Station kon deze download nu niet weghalen.",
    "The NAS at {host} didn't answer in time.": "De NAS op {host} antwoordde niet op tijd.",
    "The connection to the NAS at {host} failed ({error}).":
        "De verbinding met de NAS op {host} is mislukt ({error}).",
    "The NAS at {host} answered HTTP {status}.": "De NAS op {host} antwoordde met HTTP {status}.",
    "The NAS at {host} sent a reply AirGrabber doesn't understand.":
        "De NAS op {host} stuurde een antwoord dat AirGrabber niet begrijpt.",
    "Download Station isn't set up: enter the NAS address, user name and password in Settings.":
        "Download Station is niet ingesteld: vul het NAS-adres, de gebruikersnaam en het wachtwoord in bij Instellingen.",
    "Certificate not trusted: the NAS at {host} has a certificate this PC doesn't trust. Untick \"{setting}\" in Settings for a self-signed NAS certificate.":
        "Certificaat niet vertrouwd: de NAS op {host} heeft een certificaat dat deze pc niet vertrouwt. Vink \"{setting}\" uit in Instellingen voor een zelfondertekend NAS-certificaat.",
    "Couldn't make a secure connection to the NAS at {host}. Check that the address uses https with the NAS's HTTPS port (usually 5001), or http with its HTTP port.":
        "Kon geen beveiligde verbinding maken met de NAS op {host}. Controleer of het adres https gebruikt met de HTTPS-poort van de NAS (meestal 5001), of http met de HTTP-poort.",
    "Can't reach the NAS at {host}. Check the address in Settings and that the NAS is on.":
        "De NAS op {host} is niet bereikbaar. Controleer het adres in Instellingen en of de NAS aanstaat.",
    "The NAS at {host} redirects to {target}: use that address in Settings.":
        "De NAS op {host} verwijst door naar {target}: gebruik dat adres in Instellingen.",
    "The NAS at {host} answered with a redirect: check the address in Settings.":
        "De NAS op {host} antwoordde met een doorverwijzing: controleer het adres in Instellingen.",
    # app/services/qbittorrent.py
    "qBittorrent isn't set up: enter its address in Settings.":
        "qBittorrent is niet ingesteld: vul het adres in bij Instellingen.",
    "qBittorrent: wrong user name or password.":
        "qBittorrent: verkeerde gebruikersnaam of wachtwoord.",
    "qBittorrent didn't add the torrent. It may have it already, or the save folder may not be usable.":
        "qBittorrent heeft de torrent niet toegevoegd. Misschien heeft het hem al, of is de opslagmap niet bruikbaar.",
    "qBittorrent has blocked this computer after too many failed sign-ins. Try again later, or restart qBittorrent.":
        "qBittorrent heeft deze computer geblokkeerd na te veel mislukte aanmeldingen. Probeer later opnieuw, of herstart qBittorrent.",
    "qBittorrent wants a user name and password: enter those of its Web UI in Settings.":
        "qBittorrent vraagt een gebruikersnaam en wachtwoord: vul die van de Web-UI in bij Instellingen.",
    "qBittorrent says this .torrent file isn't valid.":
        "Volgens qBittorrent is dit .torrent-bestand ongeldig.",
    "qBittorrent didn't add the torrent. It may have it already.":
        "qBittorrent heeft de torrent niet toegevoegd. Misschien heeft het hem al.",
    "No qBittorrent Web UI answered at {host}. Check the address and that the Web UI is on (Tools → Options → Web UI).":
        "Geen qBittorrent-Web-UI gevonden op {host}. Controleer het adres en of de Web-UI aanstaat (Extra → Opties → Web-UI).",
    "qBittorrent at {host} answered HTTP {status}.":
        "qBittorrent op {host} antwoordde met HTTP {status}.",
    "qBittorrent at {host} sent a reply AirGrabber doesn't understand.":
        "qBittorrent op {host} stuurde een antwoord dat AirGrabber niet begrijpt.",
    # app/services/transmission.py
    "Transmission isn't set up: enter its address in Settings.":
        "Transmission is niet ingesteld: vul het adres in bij Instellingen.",
    "Transmission refused it: {reason}.": "Transmission weigerde het: {reason}.",
    "Transmission: wrong user name or password.":
        "Transmission: verkeerde gebruikersnaam of wachtwoord.",
    "Transmission wants a user name and password: enter them in Settings.":
        "Transmission vraagt een gebruikersnaam en wachtwoord: vul ze in bij Instellingen.",
    "Transmission refused this computer: add its address to Transmission's RPC whitelist, or turn the whitelist off.":
        "Transmission weigert deze computer: zet het adres ervan op de RPC-whitelist van Transmission, of zet de whitelist uit.",
    "No Transmission answered at {host}. Check the address and that remote access (RPC) is on.":
        "Geen Transmission gevonden op {host}. Controleer het adres en of toegang op afstand (RPC) aanstaat.",
    "Transmission at {host} answered HTTP {status}.":
        "Transmission op {host} antwoordde met HTTP {status}.",
    "Transmission at {host} sent a reply AirGrabber doesn't understand.":
        "Transmission op {host} stuurde een antwoord dat AirGrabber niet begrijpt.",
    # app/services/remote_downloads.py
    "AirGrabber can't read the downloads of {program}.":
        "AirGrabber kan de downloads van {program} niet lezen.",
    "AirGrabber can't change the downloads of {program}.":
        "AirGrabber kan de downloads van {program} niet aanpassen.",
    # app/services/tmdb.py
    "TMDB {path}: request failed ({error})": "TMDB {path}: verzoek mislukt ({error})",
    "TMDB API key is not set": "Er is geen TMDB-API-sleutel ingesteld",
    "TMDB API key contains invalid characters": "De TMDB-API-sleutel bevat ongeldige tekens",
    "TMDB rejected the API key (HTTP 401 on {path})":
        "TMDB weigert de API-sleutel (HTTP 401 op {path})",
    "TMDB {path}: not found (HTTP 404)": "TMDB {path}: niet gevonden (HTTP 404)",
    "TMDB {path}: {reason} (gave up after {n} attempts)":
        "TMDB {path}: {reason} (opgegeven na {n} pogingen)",
    "TMDB {path}: response is not valid JSON": "TMDB {path}: het antwoord is geen geldige JSON",
    "TMDB {path}: unexpected payload ({problem})": "TMDB {path}: onverwacht antwoord ({problem})",
    "TMDB {path}: expected an object with a 'results' list":
        "TMDB {path}: verwachtte een object met een lijst 'results'",
    # app/services/tvmaze.py
    "TVMaze {path}: request failed ({error})": "TVMaze {path}: verzoek mislukt ({error})",
    "TVMaze {path}: not found (HTTP 404)": "TVMaze {path}: niet gevonden (HTTP 404)",
    "TVMaze {path}: {reason} (gave up after {n} attempts)":
        "TVMaze {path}: {reason} (opgegeven na {n} pogingen)",
    "TVMaze {path}: response is not valid JSON": "TVMaze {path}: het antwoord is geen geldige JSON",
    "TVMaze {path}: unexpected payload ({problem})":
        "TVMaze {path}: onverwacht antwoord ({problem})",
    "TVMaze {path}: expected a JSON list, got {kind}":
        "TVMaze {path}: verwachtte een JSON-lijst, kreeg {kind}",
    # app/services/updates.py
    "Could not reach GitHub.": "GitHub is niet bereikbaar.",
    "GitHub doesn't have an AirGrabber 2 version yet.":
        "GitHub heeft nog geen versie 2 van AirGrabber.",
    "GitHub answered HTTP {status}.": "GitHub antwoordde met HTTP {status}.",
    "This is a development copy; it is never overwritten by an update.":
        "Dit is een ontwikkelkopie; die wordt nooit overschreven door een update.",
    "Downloading update…": "Update downloaden…",
    "Installing update…": "Update installeren…",
    "Could not unpack the update.": "Kon de update niet uitpakken.",
    "Close {player} first, then try again.": "Sluit eerst {player} en probeer het dan opnieuw.",
    # The desktop app's download (app/services/desktop_app.py, stage 5).
    "The AirGrabber app's download doesn't match its checksum.": (
        "De download van de AirGrabber-app klopt niet met zijn controlesom."
    ),
    "The AirGrabber app couldn't be unpacked.": "De AirGrabber-app kon niet worden uitgepakt.",
    "The AirGrabber app couldn't be downloaded (HTTP {status}).": (
        "De AirGrabber-app kon niet worden gedownload (HTTP {status})."
    ),
    "The AirGrabber app's download is too large.": "De download van de AirGrabber-app is te groot.",
    "The AirGrabber app couldn't be downloaded.": "De AirGrabber-app kon niet worden gedownload.",
    "The AirGrabber app's download was cut short.": (
        "De download van de AirGrabber-app is afgebroken."
    ),
    "The AirGrabber app's download has an unexpected layout.": (
        "De download van de AirGrabber-app is anders opgebouwd dan verwacht."
    ),
    "The AirGrabber app's download contains unsafe paths.": (
        "De download van de AirGrabber-app bevat onveilige paden."
    ),
    "The update's AirGrabber app couldn't be downloaded, so it is tried again later.": (
        "De AirGrabber-app van de update kon niet worden gedownload, dus het wordt later opnieuw geprobeerd."
    ),
    "Download failed: GitHub answered HTTP {status}.":
        "Downloaden mislukt: GitHub antwoordde met HTTP {status}.",
    "Download failed: the archive is unexpectedly large.":
        "Downloaden mislukt: het archief is onverwacht groot.",
    "Download failed: could not reach GitHub.": "Downloaden mislukt: GitHub is niet bereikbaar.",
    "ffmpeg isn't installed on this system.": "ffmpeg is niet geïnstalleerd op dit systeem.",
    "The download is version {version}, which is not newer than {current}.":
        "De download is versie {version}, die niet nieuwer is dan {current}.",
    "Could not clear the folder {folder}; delete it and try again.":
        "Kon de map {folder} niet leegmaken; verwijder hem en probeer opnieuw.",
    "The download is not a valid archive.": "De download is geen geldig archief.",
    "The download has no {entry}; nothing was changed.":
        "De download bevat geen {entry}; er is niets veranderd.",
    "The download has no version number; nothing was changed.":
        "De download heeft geen versienummer; er is niets veranderd.",
    "The download has an unexpected layout; nothing was changed.":
        "De download is onverwacht opgebouwd; er is niets veranderd.",
    "The download contains unsafe paths; nothing was changed.":
        "De download bevat onveilige paden; er is niets veranderd.",
    "The update failed half-way and could not be undone. Reinstall AirGrabber with the install command.":
        "De update liep halverwege mis en kon niet ongedaan gemaakt worden. Installeer AirGrabber opnieuw met het installatiecommando.",
    "Could not replace the app files (is another program using them?). Nothing was changed.":
        "Kon de app-bestanden niet vervangen (gebruikt een ander programma ze?). Er is niets veranderd.",
    # app/services/startup.py
    "AirGrabber could not be removed from Windows startup.":
        "AirGrabber kon niet uit het opstarten van Windows gehaald worden.",
    "AirGrabber could not be added to Windows startup.":
        "AirGrabber kon niet toegevoegd worden aan het opstarten van Windows.",
    # app/services/download_status.py
    "{show} Season {season}": "{show} seizoen {season}",
    # app/services/prowlarr_setup.py
    "Setting up Prowlarr…": "Prowlarr instellen…",
    # app/services/torrent_app.py
    "Installing qBittorrent…": "qBittorrent installeren…",
    "Checking the installation…": "De installatie controleren…",
    # app/services/qbittorrent_local.py
    "qBittorrent isn't running, and AirGrabber couldn't start it. Start qBittorrent, then try again.":
        "qBittorrent draait niet en AirGrabber kon het niet starten. Start qBittorrent en probeer het dan opnieuw.",
    "qBittorrent didn't start in time. Try again in a moment.":
        "qBittorrent startte niet op tijd. Probeer het zo meteen opnieuw.",
    "Close qBittorrent (right-click its tray icon › Exit), then try again: AirGrabber finishes setting it up while it's closed.":
        'Sluit qBittorrent (klik met rechts op het pictogram in het systeemvak › Afsluiten) en probeer het dan opnieuw: AirGrabber maakt het instellen af terwijl het gesloten is.',
    "AirGrabber runs on the Microsoft Store's Python, which can't change other programs' or Windows' settings. Install AirGrabber again with its installer (your library comes along), then try again.":
        "AirGrabber draait op de Python uit de Microsoft Store, die de instellingen van andere programma's en van Windows niet kan wijzigen. Installeer AirGrabber opnieuw met het installatieprogramma (je bibliotheek gaat mee) en probeer het dan opnieuw.",
    "qBittorrent wasn't found on this PC. Install it in Settings › Torrent program, then try again.":
        'qBittorrent is niet gevonden op deze pc. Installeer het bij Instellingen › Torrentprogramma en probeer het dan opnieuw.',
    # app/services/report_drop.py, Settings' Send to the developer, the window's arrival notice
    "Sending needs the cryptography package, which isn't installed. Make a report file instead and send it yourself.":
        'Versturen heeft het pakket cryptography nodig, en dat is niet geïnstalleerd. Maak in plaats daarvan een rapportbestand en stuur het zelf.',
    "Sending to the developer isn't set up in this version yet. Make a report file instead.":
        'Naar de ontwikkelaar sturen is in deze versie nog niet ingesteld. Maak in plaats daarvan een rapportbestand.',
    'The report is too big to send. Make a report file instead and send it yourself.':
        'Het rapport is te groot om te versturen. Maak in plaats daarvan een rapportbestand en stuur het zelf.',
    "The report couldn't be sent. Check your internet connection, then try again.":
        'Het rapport kon niet worden verstuurd. Controleer je internetverbinding en probeer het dan opnieuw.',
    'Send to the developer…':
        'Naar de ontwikkelaar sturen…',
    'Send the report to the developer?':
        'Het rapport naar de ontwikkelaar sturen?',
    "It holds AirGrabber's logs, its, Windows' and Python's versions and how well it has been running (memory and timings), with your Windows user name taken out, and what you write below. It is locked so only AirGrabber's developer can open it.":
        'Het bevat de logboeken van AirGrabber, de versies van AirGrabber, Windows en Python en hoe goed het liep (geheugen en tijden), zonder je Windows-gebruikersnaam, en wat je hieronder schrijft. Het is afgesloten, zodat alleen de ontwikkelaar van AirGrabber het kan openen.',
    # Lighter on battery (app/power.py)
    'Waits for the charger.':
        'Wacht op de lader.',
    'Cancelled on the PC.':
        'Geannuleerd op de pc.',
    'Phone-sized, waits for the charger':
        'Telefoonformaat, wacht op de lader',
    'The video tools are fetched once the laptop is plugged in.':
        'De videotools worden opgehaald zodra de laptop aan de lader ligt.',
    'What went wrong? (optional)':
        'Wat ging er mis? (niet verplicht)',
    'Sending…':
        'Versturen…',
    '✓ Sent to the developer. Thank you!':
        '✓ Verstuurd naar de ontwikkelaar. Bedankt!',
    'A report from a friend arrived':
        'Er is een rapport van een vriend binnengekomen',
    '{n} reports from friends arrived':
        'Er zijn {n} rapporten van vrienden binnengekomen',
    'Install AirGrabber again':
        'AirGrabber opnieuw installeren',
    'In PowerShell, run:':
        'Voer in PowerShell uit:',
    # What's new in 4.4.0 (app/whats_new.py)
    "Settings is simpler: seven everyday pages, and everything else under Advanced.":
        "Instellingen is eenvoudiger: zeven gewone pagina's, en al het andere onder Geavanceerd.",
    "Choosing a download? The list shows which one you have, and warns about another language or subtitles in the picture.":
        "Een download kiezen? De lijst toont welke je al hebt, en waarschuwt voor een andere taal of ondertitels in het beeld.",
    "After Choose another…, your pick takes the old one's place without asking you a second time.":
        "Na Een andere kiezen… neemt jouw keuze de plaats van de oude in, zonder je nog eens iets te vragen.",
    "Beam plays in English when the file has it. A film made in another language keeps its own sound.":
        "Beam speelt in het Engels als dat in het bestand zit. Een film in een andere taal houdt zijn eigen geluid.",
    "Beam: subtitles not good? Look for others and keep both. Forced subtitles are now called Foreign speech only.":
        "Beam: slechte ondertitels? Zoek andere en houd beide. Geforceerd heet nu Alleen anderstalige stukken.",
    "Settings › This PC has a new choice: Release, or Beta to get new things first.":
        "Instellingen › Deze pc heeft een nieuwe keuze: Release, of Beta om nieuwe dingen als eerste te krijgen.",
    # What's new in 4.3.1 (app/whats_new.py)
    "Fixed: a hidden setting could stop AirGrabber's own Prowlarr from starting. AirGrabber now switches it off itself.":
        "Opgelost: een verborgen instelling kon AirGrabbers eigen Prowlarr tegenhouden. AirGrabber zet die nu zelf uit.",
    "More sites and Use it away from home work again on a PC that had that setting.":
        "Meer sites en Buitenshuis gebruiken werken weer op een pc die deze instelling had.",
    "The check after an update now runs on such a PC too.":
        "De controle na een update werkt nu ook op zo'n pc.",
    # What's new in 4.3.0 (app/whats_new.py)
    "Move a film, show, season or episode to your library with a right-click, and undo it if you change your mind.":
        "Verplaats een film, serie, seizoen of aflevering met een rechtsklik naar je bibliotheek, en maak het zo ongedaan.",
    "Delete video files from the Library page: they can be put back for 30 days. Only library managers can.":
        "Verwijder videobestanden op de pagina Bibliotheek: 30 dagen terug te zetten. Alleen bibliotheekbeheerders kunnen dit.",
    "Paste a magnet link on the Downloads page to add it to your downloads.":
        "Plak een magnetlink op de pagina Downloads om die aan je downloads toe te voegen.",
    "After an update AirGrabber checks itself, repairs what is missing, and asks first when that is VLC.":
        "Na een update controleert AirGrabber zichzelf en herstelt wat ontbreekt; voor VLC vraagt het dat eerst.",
    "Finished downloads leave qBittorrent once their video is in your library; the video stays.":
        "Klare downloads verdwijnen uit qBittorrent zodra de video in je bibliotheek staat; de video blijft.",
    "Check now on the Library page looks in your folders and Plex, and films can leave your list once they are ready.":
        "Nu controleren kijkt echt in je mappen en Plex, en films kunnen van je lijst verdwijnen zodra ze klaar zijn.",
    # What's new in 4.2.4 (app/whats_new.py)
    "Fixed: AirGrabber no longer downloads another show whose name only starts the same.":
        "Opgelost: AirGrabber downloadt geen andere serie meer waarvan de naam alleen hetzelfde begint.",
    "Searching works again when an old Prowlarr on this PC has stopped: after a day AirGrabber uses its own.":
        "Zoeken werkt weer als een oude Prowlarr op deze pc gestopt is: na een dag gebruikt AirGrabber zijn eigen.",
    "Don't want to wait? After an hour you can choose Install Prowlarr in Settings, under Quality & sources.":
        "Wil je niet wachten? Na een uur kun je Prowlarr installeren kiezen in Instellingen, onder Kwaliteit en bronnen.",
    # What's new in 4.2.3 (app/whats_new.py)
    "Fixed: Play now works when you use your own folders without Plex.":
        "Opgelost: Afspelen werkt nu ook als je je eigen mappen gebruikt zonder Plex.",
    "Beam remembers your place in those videos and goes on to the next episode.":
        "Beam onthoudt waar je was in die video's en gaat door met de volgende aflevering.",
    "Find subtitles in Beam works for them too.":
        "Ondertitels zoeken in Beam werkt er ook voor.",
    # What's new in 4.2.2 (app/whats_new.py)
    "Fixed: AirGrabber stays clickable while a card shows in the corner.":
        "Opgelost: AirGrabber blijft klikbaar terwijl er een kaart in de hoek staat.",
    "The empty space around and between the cards no longer catches your clicks.":
        "De lege ruimte rond en tussen de kaarten vangt je klikken niet meer op.",
    "Cards still stay on top, and you can click them, drag them away or right-click them.":
        "Kaarten blijven bovenop, en je kunt ze aanklikken, wegslepen of met rechts aanklikken.",
    # What's new in 4.2.1 (app/whats_new.py)
    "Cards in the corner show your downloads, MediaForge's work and what's ready to watch.":
        "Kaarten in de hoek tonen je downloads, het werk van MediaForge en wat klaar is om te kijken.",
    "Library: one Filters button for quality, watched, years, length and rating, which you can combine.":
        "Bibliotheek: één knop Filters voor kwaliteit, bekeken, jaren, lengte en beoordeling, die je kunt combineren.",
    "A better version you pick yourself replaces the old one, which moves to the Duplicates folder.":
        "Een betere versie die je zelf kiest vervangt de oude, en die gaat naar de map Duplicates.",
    "Episodes and films you already have can be downloaded again, and download cards show the file's name.":
        "Afleveringen en films die je al hebt kun je opnieuw downloaden, en downloadkaarten tonen de bestandsnaam.",
    "People & devices shows a card per person, with their devices and which ones are on now.":
        "Personen en apparaten toont een kaart per persoon, met hun apparaten en welke nu aan staan.",
    "Beam: the mini player keeps the film's shape as you resize it, and a right-click opens a menu.":
        "Beam: de minispeler houdt de vorm van de film als je hem groter of kleiner maakt, en rechtsklikken opent een menu.",
    # What's new in 4.2.0 (app/whats_new.py)
    "News for what you follow": "Nieuws over wat je volgt",
    "Headlines about the shows and films you follow, read and matched on your own PC.":
        "Koppen over de series en films die je volgt, op je eigen pc gelezen en gekoppeld.",
    "Reach AirGrabber from anywhere, over a private connection that only your own devices can use.":
        "Bereik AirGrabber overal, via een privéverbinding die alleen je eigen apparaten kunnen gebruiken.",
    "People & devices": "Personen en apparaten",
    "See who has which device and what each person may do, all in one place.":
        "Zie wie welk apparaat heeft en wat elke persoon mag, allemaal op één plek.",
    "Downloads are cards that show each step, and Choose another… swaps a download that stands still.":
        "Downloads zijn kaarten die elke stap tonen, en Kies een andere… wisselt een download die stilstaat.",
    "Tonight's picks and four For you rows on the Library page, and the calendar shows films too.":
        "Tips voor vanavond en vier rijen Voor jou op de Bibliotheek-pagina, en de kalender toont ook films.",
    "Film and show pages are new, with a trailer, More like this, and Upgrade… for films below 1080p.":
        "Film- en seriepagina's zijn nieuw, met een trailer, Meer zoals dit, en Upgrade… voor films onder 1080p.",
    "▶ Play can open in VLC (Settings › Play in) and always says why when something goes wrong.":
        "▶ Afspelen kan in VLC openen (Instellingen › Afspelen in) en zegt altijd waarom als er iets misgaat.",
    "Settings › Updates & backup › Install AirGrabber again… repairs AirGrabber in one click, VLC included.":
        "Instellingen › Updates en back-up › AirGrabber opnieuw installeren… herstelt AirGrabber met één klik, VLC inbegrepen.",
    "AirGrabber starts faster, uses less memory, and its databases repair themselves from a daily backup.":
        "AirGrabber start sneller, gebruikt minder geheugen, en zijn databases herstellen zichzelf met een dagelijkse back-up.",
    # What's new in 4.1.0 (app/whats_new.py)
    "One bell shows what needs you and what happened in the last week.":
        "Eén bel toont wat jou nodig heeft en wat er de afgelopen week gebeurde.",
    "Search finds your library, films, series and people in one go.":
        "Zoeken vindt je bibliotheek, films, series en personen in één keer.",
    "The new Windows app is quicker, helps you set up, and a short tour shows you around.":
        "De nieuwe Windows-app is sneller, helpt je bij het instellen en een korte rondleiding laat je alles zien.",
    "Adding a .torrent to Download Station on an older NAS (DSM 6) works again.":
        "Een .torrent toevoegen aan Download Station op een oudere NAS (DSM 6) werkt weer.",
    "Your shows, films, library and MediaForge are all in it, and you can cast to your TV.":
        'Je series, films, bibliotheek en MediaForge zitten er allemaal in, en je kunt naar je tv casten.',
    "Prefer the old window? Settings › Updates & backup takes you back, and back again.":
        'Liever het oude venster? Instellingen › Updates en back-up brengt je terug, en weer heen.',
    # What's new in 3.34.0 (app/whats_new.py)
    "On battery AirGrabber saves power: big jobs wait for the charger, and checks run less often.":
        'Op de batterij spaart AirGrabber stroom: grote klussen wachten op de lader, en controles lopen minder vaak.',
    "Send to the developer… also says how well AirGrabber has been running (memory and timings), never what you watch.":
        'Naar de ontwikkelaar sturen… vertelt ook hoe goed AirGrabber liep (geheugen en tijden), nooit wat je kijkt.',
    "Posters you haven't seen for six months are cleared from the cache and come back when needed.":
        'Posters die je zes maanden niet hebt gezien, worden uit de cache gehaald en komen terug wanneer nodig.',
    "Send to the developer… now has a box where you can say what went wrong.":
        "Naar de ontwikkelaar sturen… heeft nu een vak waarin je kunt zeggen wat er misging.",
    "Continue watching shows what you watched last first.":
        "Verder kijken toont wat je het laatst keek als eerste.",
    "Beam: the pause sign stays a moment longer and fades away, and the controls have no outline.":
        "Beam: het pauzeteken blijft iets langer staan en vervaagt, en de bediening heeft geen rand meer.",
    "Beam: the ✕ in the corner is round, and a click on it always closes.":
        "Beam: de ✕ in de hoek is rond, en een klik erop sluit altijd.",
    'Settings › Updates & backup › Send to the developer… sends a report straight to the developer, locked.':
        'Instellingen › Updates en back-up › Naar de ontwikkelaar sturen… stuurt een rapport, afgesloten, naar de ontwikkelaar.',
    "Films Plex got wrong show their real title and poster, and Fix match puts them right in Plex.":
        "Films die Plex verkeerd had, tonen hun echte titel en poster, en Koppeling herstellen zet ze ook in Plex goed.",
    "qBittorrent: AirGrabber now says why it can't connect, and Reinstall qBittorrent… keeps your choice.":
        "qBittorrent: AirGrabber zegt nu waarom het niet kan verbinden, en qBittorrent opnieuw installeren… houdt je keuze.",
    # app/ui/fix_match_dialog.py (a Library film card Plex got wrong)
    'Fix match in Plex': 'Koppeling in Plex herstellen',
    'Fix match in Plex…': 'Koppeling in Plex herstellen…',
    'Fix match': 'Koppeling herstellen',
    'Plex took this file for another film: pick the right one.': 'Plex heeft dit bestand aan de verkeerde film gekoppeld: kies de juiste.',
    'Which film is this? Plex uses the one you pick for its title and poster.': 'Welke film is dit? Plex gebruikt degene die je kiest voor de titel en de poster.',
    'TMDB found no film by that name. Try fewer words.': 'TMDB vond geen film met die naam. Probeer minder woorden.',
    'Asking Plex…': 'Plex vragen…',
    "Plex couldn't match it to that film. Try another one.": 'Plex kon het niet aan die film koppelen. Probeer een andere.',
    'Plex is fixing {name}. Its card updates in a moment.': 'Plex herstelt {name}. De kaart wordt zo bijgewerkt.',
    "qBittorrent is waiting for you: accept its notice in its window, then try again.":
        "qBittorrent wacht op je: accepteer de melding in het venster van qBittorrent en probeer het dan opnieuw.",
    # app/services/quick_download.py
    "Grabbing the best one…": "De beste downloaden…",
    ", {n} source still searching": ", {n} bron zoekt nog",
    ", {n} sources still searching": ", {n} bronnen zoeken nog",
    "The sources that can search this are resting after repeated failures; "
    "try again in a few minutes.":
        "De bronnen die dit kunnen zoeken rusten even na herhaalde fouten; "
        "probeer het over een paar minuten opnieuw.",
    # app/services/airdates.py
    "That doesn't look like the text from airdates.tv's \"Export your color selection\".":
        "Dat lijkt niet op de tekst van \"Export your color selection\" op airdates.tv.",
    "airdates.tv lookup failed ({error})": "Opzoeken op airdates.tv mislukt ({error})",
    "airdates.tv answered {reason}": "airdates.tv antwoordde met {reason}",
    "airdates.tv could not be reached ({reason})": "airdates.tv is niet bereikbaar ({reason})",
    # app/services/search.py
    "not available for this search": "niet beschikbaar voor deze zoekopdracht",
    "disabled in Settings": "uitgezet in Instellingen",
    "movies only": "alleen films",
    "TV only": "alleen series",
    "not configured": "niet ingesteld",
    "needs an IMDb id": "heeft een IMDb-ID nodig",
    "timed out": "duurde te lang",
    "resting after failing, back in {minutes} min": "rust na fouten, over {minutes} min terug",
    "unexpected error": "onverwachte fout",
    "Prowlarr is not available": "Prowlarr is niet beschikbaar",
    # app/indexers/base.py
    "{label}: request to {path} failed ({error})": "{label}: verzoek naar {path} mislukt ({error})",
    "no response from {path} ({error})": "geen antwoord van {path} ({error})",
    "{path} answered HTTP {status}": "{path} antwoordde met HTTP {status}",
    "{n} attempt": "{n} poging",
    "{n} attempts": "{n} pogingen",
    "{label}: {reason}; gave up after {attempts}": "{label}: {reason}; opgegeven na {attempts}",
    "{label}: {path} answered HTTP {status}": "{label}: {path} antwoordde met HTTP {status}",
    "{label}: {path} did not answer with valid JSON": "{label}: {path} gaf geen geldige JSON terug",
    "{label}: unexpected answer from {path} ({detail})":
        "{label}: onverwacht antwoord van {path} ({detail})",
    # app/indexers/prowlarr.py
    "Prowlarr: the URL answered, but not like Prowlarr does; check the URL":
        "Prowlarr: de URL antwoordt, maar niet zoals Prowlarr; controleer de URL",
    "Prowlarr: no site answered in time": "Prowlarr: geen enkele site antwoordde op tijd",
    "Prowlarr is starting: try again in a moment": "Prowlarr start nog op: probeer het zo nog eens",
    "Prowlarr is not set up: enter its URL and API key in Settings":
        "Prowlarr is niet ingesteld: vul de URL en API-sleutel in bij Instellingen",
    "Prowlarr API key contains invalid characters":
        "De Prowlarr-API-sleutel bevat ongeldige tekens",
    "Prowlarr rejected the API key": "Prowlarr weigert de API-sleutel",
    "Prowlarr: {path} not found (HTTP 404); check the URL":
        "Prowlarr: {path} niet gevonden (HTTP 404); controleer de URL",
    # app/services/backup.py (Backup & move)
    "AirGrabber backup {date}": "AirGrabber-back-up {date}",
    "That file isn't an AirGrabber backup.": "Dat bestand is geen back-up van AirGrabber.",
    "This backup is damaged and can't be loaded.":
        "Deze back-up is beschadigd en kan niet geladen worden.",
    "This backup was made by a newer AirGrabber ({version}). Update AirGrabber, then load it again.":
        "Deze back-up is gemaakt met een nieuwere AirGrabber ({version}). Werk AirGrabber bij en laad hem dan opnieuw.",
    "This backup was made by a newer AirGrabber. Update AirGrabber, then load it again.":
        "Deze back-up is gemaakt met een nieuwere AirGrabber. Werk AirGrabber bij en laad hem dan opnieuw.",
    "Couldn't read that file.": "Kon dat bestand niet lezen.",
    "Couldn't save the backup there. Choose another folder.":
        "Kon de back-up daar niet opslaan. Kies een andere map.",
    # app/ui/plex_settings.py, app/ui/plex_connect.py and Settings' Plex page
    "Plex": "Plex",
    "Have a Plex server? Connect it and Plex is your library.":
        "Heb je een Plex-server? Koppel hem en Plex is je bibliotheek.",
    "Connect Plex and it becomes a shelf beside your folders.":
        "Verbind Plex en het wordt een plank naast je mappen.",
    "Connect to Plex…": "Verbinden met Plex…",
    "With and without a library": "Met en zonder bibliotheek",
    "What does a library add?": "Wat voegt een bibliotheek toe?",
    # app/ui/folders_page.py
    "not counted": "niet meegeteld",
    "Sorted files go here, but it isn't in the list: what's in it isn't counted. \"+ Add a folder\" lists it.":
        "Gesorteerde bestanden gaan hierheen, maar de map staat niet in de lijst: wat erin staat telt "
        "niet mee. \"+ Map toevoegen\" zet hem erbij.",
    "Library folders": "Bibliotheekmappen",
    "Where sorted files go": "Waar gesorteerde bestanden heen gaan",
    # app/ui/settings_chips.py
    "A name, or a few separated with commas": "Een naam, of een paar gescheiden door komma's",
    # app/ui/settings_overview.py
    "{program} on this PC, ready": "{program} op deze pc, klaar",
    "{program} on this PC": "{program} op deze pc",
    "On this PC: no torrent program found yet": "Op deze pc: nog geen torrentprogramma gevonden",
    "On this PC: the torrent program needs you": "Op deze pc: het torrentprogramma heeft je nodig",
    "A NAS or another computer, not set up yet": "Een NAS of andere computer, nog niet ingesteld",
    ".torrent files to a folder": ".torrent-bestanden naar een map",
    "{quality} · {sources}": "{quality} · {sources}",
    "Series {series}, movies {movies} · {sources}": "Series {series}, films {movies} · {sources}",
    "{sites} + Prowlarr": "{sites} + Prowlarr",
    "No site to search": "Geen site om te doorzoeken",
    "On for new shows and films · waits {hours}": "Aan voor nieuwe series en films · wacht {hours}",
    "On for new shows · waits {hours}": "Aan voor nieuwe series · wacht {hours}",
    "On for new films · waits {hours}": "Aan voor nieuwe films · wacht {hours}",
    "Off for new shows and films": "Uit voor nieuwe series en films",
    "Your Series and Movies folders aren't chosen yet": "Je mappen Series en Films zijn nog niet gekozen",
    "Your Series folder isn't chosen yet": "Je map Series is nog niet gekozen",
    "Your Movies folder isn't chosen yet": "Je map Films is nog niet gekozen",
    "{films} · {series}": "{films} · {series}",
    "{n} series folder": "{n} seriesmap",
    "{n} series folders": "{n} seriesmappen",
    "{n} film folder": "{n} filmmap",
    "{n} film folders": "{n} filmmappen",
    "No folders chosen yet": "Nog geen mappen gekozen",
    "Watching · {rules}": "Bewaakt · {rules}",
    "Paused · {rules}": "Gepauzeerd · {rules}",
    "{n} rule on": "{n} regel aan",
    "{n} rules on": "{n} regels aan",
    "No language chosen": "Geen taal gekozen",
    "{plex} · your folders too": "{plex} · en je eigen mappen",
    "Your own folders: {films} · {series}": "Je eigen mappen: {films} · {series}",
    "No library yet: connect Plex or count your folders": "Nog geen bibliotheek: verbind Plex of tel je mappen",
    "TMDB key set": "TMDB-sleutel ingevuld",
    "No TMDB key yet": "Nog geen TMDB-sleutel",
    "OpenSubtitles account: {name}": "OpenSubtitles-account: {name}",
    "OpenSubtitles without an account": "OpenSubtitles zonder account",
    "Version {version} · updates by themselves": "Versie {version} · werkt zichzelf bij",
    "Version {version} · updates when you choose": "Versie {version} · bijwerken wanneer jij wilt",
    "On this PC: looking for the torrent program…": "Op deze pc: torrentprogramma zoeken…",
    "Not undone: another change of the folders is still under way.":
        "Niet ongedaan gemaakt: er loopt nog een andere wijziging van de mappen.",
    "On this PC: installing qBittorrent…": "Op deze pc: qBittorrent installeren…",
    "On this PC: setting up qBittorrent…": "Op deze pc: qBittorrent instellen…",
    "On this PC: reinstalling qBittorrent…": "Op deze pc: qBittorrent opnieuw installeren…",
    "qBittorrent on this PC still asks about each download":
        "qBittorrent op deze pc vraagt nog bij elke download iets",
    "On this PC: close qBittorrent to finish setting it up":
        "Op deze pc: sluit qBittorrent om het instellen af te maken",
    "Watching, but no rule is on": "Bewaakt, maar er staat geen regel aan",
    "In the tray": "In het systeemvak",
    "Closes fully": "Sluit helemaal af",
    "starts with Windows": "start met Windows",
    "doesn't start with Windows": "start niet met Windows",
    "▸ Show": "▸ Tonen",
    "▾ Hide": "▾ Verbergen",
    "Without a library": "Zonder bibliotheek",
    "With Plex or your folders": "Met Plex of je mappen",
    "Phone app (needs a library)": "Telefoon-app (bibliotheek nodig)",
    "Search, download and follow shows and films": "Series en films zoeken, downloaden en volgen",
    "Rename and sort files with MediaForge": "Bestanden hernoemen en ordenen met MediaForge",
    "Never download the same release twice": "Nooit dezelfde release twee keer downloaden",
    "Skip what's already in your library": "Overslaan wat al in je bibliotheek staat",
    "See which episodes you have and which are missing": "Zien welke afleveringen je hebt en welke ontbreken",
    "The Library page with your posters": "De bibliotheekpagina met je posters",
    "Find the gaps in your seasons": "De gaten in je seizoenen vinden",
    "New files count soon after MediaForge moves them": "Nieuwe bestanden tellen kort nadat MediaForge ze verplaatst mee",
    "Use the phone app": "De telefoon-app gebruiken",
    "Browse your library on the phone": "Je bibliotheek op de telefoon bekijken",
    "Play on your TVs": "Afspelen op je tv's",
    "Take films and episodes along": "Films en afleveringen meenemen",
    "Keep track of what you've watched": "Bijhouden wat je hebt gekeken",
    "↻ Check now": "↻ Nu controleren",
    "Disconnect": "Verbinding verbreken",
    "Libraries:": "Bibliotheken:",
    "Server:": "Server:",
    "Play in": "Afspelen in",
    "Offer {player} in Explorer's \"Open with\" for any video":
        "Bied {player} aan bij \"Openen met\" in Verkenner, voor elke video",
    "That video isn't there any more.": "Die video is er niet meer.",
    "Finding the file…": "Het bestand wordt gezocht…",
    "That isn't a video file.": "Dat is geen videobestand.",
    "Subtitles added from the file.": "Ondertitels uit het bestand toegevoegd.",
    "Sound output…": "Geluidsuitvoer…",
    "Windows' choice": "De keuze van Windows",
    "Sound: {output}": "Geluid: {output}",
    "That sound output went away: back to Windows' choice":
        "Die geluidsuitvoer is weg: terug naar de keuze van Windows",
    "Picture shape: {shape}": "Beeldvorm: {shape}",
    "Repeat this video (R)": "Deze video herhalen (R)",
    "Repeating this video": "Deze video wordt herhaald",
    "Not repeating": "Niet herhalen",
    "Screenshot (S)": "Schermafbeelding (S)",
    "Screenshot saved in your Pictures folder": "Schermafbeelding bewaard in je map Afbeeldingen",
    "The screenshot couldn't be saved": "De schermafbeelding kon niet bewaard worden",
    "Screenshot": "Schermafbeelding",
    "Repeat this video": "Deze video herhalen",
    "The video stopped part-way: the network or the share may have dropped. Press play to carry on.":
        "De video stopte halverwege: het netwerk of de gedeelde map is mogelijk weggevallen. Druk op afspelen om verder te gaan.",
    # The player, round 3 (app/media_player.py's TEXTS)
    "Clearer voices (D)": "Duidelijkere stemmen (D)",
    "Clearer voices on": "Duidelijkere stemmen aan",
    "Clearer voices off": "Duidelijkere stemmen uit",
    "Picture: {level} (L)": "Beeld: {level} (L)",
    "Picture: {level}": "Beeld: {level}",
    "Brighter": "Lichter",
    "Brightest": "Nog lichter",
    "Fill the window (A)": "Venster vullen (A)",
    "Chapters (PgUp / PgDn)": "Hoofdstukken (PgUp / PgDn)",
    "Chapter {number}": "Hoofdstuk {number}",
    "Sleep timer: {state} (T)": "Slaaptimer: {state} (T)",
    "Sleep timer: {state}": "Slaaptimer: {state}",
    "End of this video": "Einde van deze video",
    "{n} min": "{n} min",
    "Sleep timer: paused": "Slaaptimer: gepauzeerd",
    "Size: {size}": "Grootte: {size}",
    "Subtitles: {size}": "Ondertitels: {size}",
    "Extra large": "Extra groot",
    "Higher on the screen": "Hoger in beeld",
    "Keyboard shortcuts (?)": "Sneltoetsen (?)",
    "Keyboard shortcuts": "Sneltoetsen",
    "Space": "Spatie",
    "F / double-click": "F / dubbelklik",
    "Hold the mouse": "Muis ingedrukt houden",
    "Play / pause": "Afspelen / pauzeren",
    "Back 10 s / forward 30 s": "10 s terug / 30 s vooruit",
    "Louder / softer": "Harder / zachter",
    "Mute": "Geluid uit",
    "Full screen": "Volledig scherm",
    "Mini player": "Minispeler",
    "Leave full screen": "Volledig scherm verlaten",
    "Next / previous episode": "Volgende / vorige aflevering",
    "Previous / next chapter": "Vorig / volgend hoofdstuk",
    "Next subtitles / sound track": "Volgende ondertitels / geluidsspoor",
    "Subtitles earlier / later": "Ondertitels eerder / later",
    "Sound earlier / later": "Geluid eerder / later",
    "Slower / faster / normal speed": "Trager / sneller / normale snelheid",
    "Fill the window / whole picture": "Venster vullen / hele beeld",
    "Clearer voices": "Duidelijkere stemmen",
    "Brighter picture": "Lichter beeld",
    "Sleep timer": "Slaaptimer",
    "Faster while held": "Sneller zolang ingedrukt",
    "This list": "Deze lijst",
    # The player, round 4
    "Ends at {time}": "Klaar om {time}",
    "Skip credits": "Aftiteling overslaan",
    "Paused: this PC was locked": "Gepauzeerd: deze pc werd vergrendeld",
    "Paused: the headphones or speakers went away": "Gepauzeerd: de koptelefoon of speakers vielen weg",
    "VLC": "VLC",
    "Not checked yet": "Nog niet gecontroleerd",
    "No show or film libraries found on this server":
        "Geen serie- of filmbibliotheken gevonden op deze server",
    "your Plex server": "je Plex-server",
    "Connected to {server}": "Verbonden met {server}",
    "Plex didn't answer": "Plex reageerde niet",
    "Plex asks to connect again": "Plex vraagt om opnieuw te verbinden",
    "Your Plex account has no server AirGrabber can read":
        "Je Plex-account heeft geen server die AirGrabber kan lezen",
    "Choose which Plex server AirGrabber reads": "Kies welke Plex-server AirGrabber leest",
    "Plex's answer didn't read": "Het antwoord van Plex was onleesbaar",
    "{reason}: the last list from {when} is used": "{reason}: de laatste lijst van {when} wordt gebruikt",
    "{episodes} of {series} · {films} · checked {when}":
        "{episodes} van {series} · {films} · laatst gekeken: {when}",
    "{n} of your series": "{n} van je series",
    "Disconnect from Plex?": "Verbinding met Plex verbreken?",
    "AirGrabber forgets its Plex sign-in and what it read from Plex. Nothing changes in Plex itself.":
        "AirGrabber vergeet de aanmelding bij Plex en wat het uit Plex las. In Plex zelf verandert niets.",
    "Connect to Plex": "Verbinden met Plex",
    "Go to plex.tv/link, sign in if asked, and enter this code:":
        "Ga naar plex.tv/link, meld je aan als daarom gevraagd wordt en vul deze code in:",
    "Open plex.tv/link": "plex.tv/link openen",
    "Getting a code from Plex…": "Code ophalen bij Plex…",
    "⟳ Waiting for you to enter the code…": "⟳ Wachten tot je de code invult…",
    "This code has expired.": "Deze code is verlopen.",
    "Get a new code": "Nieuwe code ophalen",
    "Plex didn't answer. Check the internet connection and try again.":
        "Plex reageerde niet. Controleer de internetverbinding en probeer het opnieuw.",
    # app/ui/backup_dialog.py
    "Save a backup": "Back-up opslaan",
    "Include keys and passwords": "Sleutels en wachtwoorden meenemen",
    "Anyone with the file can then use them. Keep it somewhere safe.":
        "Iedereen met het bestand kan ze dan gebruiken. Bewaar het op een veilige plek.",
    "Save…": "Opslaan…",
    "Saving…": "Bezig met opslaan…",
    "Backup saved": "Back-up opgeslagen",
    "The keys and passwords are in it: keep it somewhere safe.":
        "De sleutels en wachtwoorden zitten erin: bewaar het op een veilige plek.",
    "Load a backup": "Back-up laden",
    "Reading the backup…": "Back-up lezen…",
    "Can't load this file": "Kan dit bestand niet laden",
    "Nothing was changed.": "Er is niets veranderd.",
    "Loading the backup didn't work.": "Het laden van de back-up is niet gelukt.",
    "Load this backup?": "Deze back-up laden?",
    "Replace": "Vervangen",
    "Your shows, watchlist and settings become the backup's. Keys and passwords it doesn't have stay as they are, and so do things that belong to this computer: AirGrabber's own search sites, and folders that can't exist here.":
        "Je series, kijklijst en instellingen worden die van de back-up. Sleutels en wachtwoorden die er niet in zitten, blijven zoals ze zijn, net als wat bij deze computer hoort: de eigen zoeksites van AirGrabber en mappen die hier niet kunnen bestaan.",
    "AirGrabber's own search sites on this computer stay as they were: the backup's were on the other computer.":
        "De eigen zoeksites van AirGrabber op deze computer blijven zoals ze waren: die van de back-up stonden op de andere computer.",
    "Folders in the backup that can't exist on this computer weren't taken: yours stay.":
        "Mappen uit de back-up die op deze computer niet kunnen bestaan, zijn niet overgenomen: die van jou blijven.",
    "Add to what I have": "Toevoegen aan wat ik heb",
    "The backup's shows and films join yours; where you have one already, yours stays. Your settings don't change.":
        "De series en films uit de back-up komen bij de jouwe; wat je al hebt, blijft zoals het is. Je instellingen veranderen niet.",
    "Loading the backup…": "Bezig met laden…",
    "Backup loaded": "Back-up geladen",
    "Your settings are now the backup's.": "Je instellingen zijn nu die van de back-up.",
    "Your downloads keep using qBittorrent on this PC.":
        "Je downloads blijven naar qBittorrent op deze pc gaan.",
    "Check your folders in Settings: they may be different on this PC.":
        "Kijk je mappen na in Instellingen: die kunnen op deze pc anders zijn.",
    "AirGrabber runs on another computer, and it sorts your files there.":
        "AirGrabber draait op een andere computer en sorteert je bestanden daar.",
    "Keys and passwords weren't in the backup. Fill in any you need in Settings.":
        "Er zaten geen sleutels en wachtwoorden in de back-up. Vul in Instellingen in wat je nodig hebt.",
    "AirGrabber backup": "AirGrabber-back-up",
    "All files": "Alle bestanden",
    "{n} show": "{n} serie",
    "{n} shows": "{n} series",
    "{n} film on the watchlist": "{n} film op de kijklijst",
    "{n} films on the watchlist": "{n} films op de kijklijst",
    "settings": "instellingen",
    "Saved {date} by AirGrabber {version}": "Opgeslagen op {date} met AirGrabber {version}",
    "Saved {date}": "Opgeslagen op {date}",
    "{n} download in the history": "{n} download in de geschiedenis",
    "{n} downloads in the history": "{n} downloads in de geschiedenis",
    "with keys and passwords": "met sleutels en wachtwoorden",
    "without keys and passwords": "zonder sleutels en wachtwoorden",
    "Added: {shows}, {films}.": "Toegevoegd: {shows}, {films}.",
    "Removed, as they aren't in the backup: {shows}, {films}.":
        "Verwijderd, want niet in de back-up: {shows}, {films}.",
    "{n} download added to the history.": "{n} download toegevoegd aan de geschiedenis.",
    "{n} downloads added to the history.": "{n} downloads toegevoegd aan de geschiedenis.",
    # app/ui/settings_dialog.py (Backup)
    "Backup": "Back-up",
    "One file with your followed shows, film watchlist, download history and settings. Load it on this PC or another one: you see what's in it before anything changes.":
        "Eén bestand met je gevolgde series, je kijklijst, je downloadgeschiedenis en je instellingen. Laad het op deze pc of een andere: je ziet eerst wat erin zit, voor er iets verandert.",
    "Save a backup…": "Back-up opslaan…",
    "Load a backup…": "Back-up laden…",
    # app/ui/settings_dialog.py, app/ui/server_move_dialog.py, app/services/server_move.py,
    # app/ui/main_window.py (Move to a server)
    "Move to a server": "Naar een server verhuizen",
    "AirGrabber on a NAS or another PC, doing the automatic downloads and the sorting for everyone. This makes the file that moves your things there.":
        "AirGrabber op een NAS of een andere pc, die de automatische downloads en het sorteren voor iedereen doet. Dit maakt het bestand dat je spullen daarheen verhuist.",
    "Move to a server…": "Naar een server verhuizen…",
    "This PC's background work": "Achtergrondwerk van deze pc",
    "Off when a server does it: no syncs, automatic downloads or sorting here. Takes effect at the next start.":
        "Uit als een server het doet: hier dan geen synchronisatie, automatische downloads of sorteren. Werkt vanaf de volgende start.",
    "This makes one file to copy into the server's import folder. The server moves your shows, watchlists, history and settings in at its first start, and your phones keep working.":
        "Dit maakt één bestand om naar de importmap van de server te kopiëren. De server neemt je series, kijklijsten, geschiedenis en instellingen over bij zijn eerste start, en je telefoons blijven werken.",
    "Where does the server find each folder? Fill in its path there, like /media/series. Leave a folder empty when the server doesn't have it.":
        "Waar vindt de server elke map? Vul het pad daar in, zoals /media/series. Laat een map leeg als de server ze niet heeft.",
    "On this PC": "Op deze pc",
    "On the server": "Op de server",
    "/media/…": "/media/…",
    "Looking at your folders…": "Je mappen bekijken…",
    "No folders found. Add the ones the server has.": "Geen mappen gevonden. Voeg die toe die de server heeft.",
    "Add a folder…": "Map toevoegen…",
    "Posters too (bigger file)": "Ook de posters (groter bestand)",
    "Make the file": "Bestand maken",
    "Making the file…": "Bestand maken…",
    "The file is ready": "Het bestand is klaar",
    "Open the data folder": "Gegevensmap openen",
    "Next:": "Daarna:",
    "1. Copy the file into the server's import folder (with Docker: the data folder's import folder).":
        "1. Kopieer het bestand naar de importmap van de server (met Docker: de map import in de gegevensmap).",
    "2. Start or restart the server.": "2. Start de server, of start hem opnieuw.",
    "3. At its first start the server moves it all in.": "3. Bij zijn eerste start neemt de server alles over.",
    "Turn this PC's background work off": "Achtergrondwerk van deze pc uitzetten",
    "The server then does the automatic downloads and the sorting; this PC keeps the player and Explorer's extras. Takes effect at the next start; switch it back in Settings → Updates & backup.":
        "De server doet dan de automatische downloads en het sorteren; deze pc houdt de speler en de extra's in Verkenner. Werkt vanaf de volgende start; zet het terug in Instellingen → Updates en back-up.",
    "Fill in where the server has at least one folder, like /media/series.":
        "Vul in waar de server minstens één map heeft, zoals /media/series.",
    "The file couldn't be made. Is there enough free space?":
        "Het bestand kon niet gemaakt worden. Is er genoeg vrije ruimte?",
    "This PC's background work is off: the server does it (Settings → Updates & backup).":
        "Het achtergrondwerk van deze pc staat uit: de server doet het (Instellingen → Updates en back-up).",
    # app/ui/welcome_dialog.py (Backup)
    "Moving from another PC? Load a backup": "Kom je van een andere pc? Laad een back-up",
    # "Ask first" and what each person may do (app/services/approvals.py, app/services/phone)
    "Only a library manager can do this, so ask the person who set up AirGrabber to let you, under People.":
        "Alleen een bibliotheekbeheerder kan dit, dus vraag degene die AirGrabber heeft ingesteld om je dit toe te staan, onder Personen.",
    "You can't do this, so ask a library manager to change what you can do, under People.":
        "Dit kun je niet, dus vraag een bibliotheekbeheerder om te wijzigen wat je mag, onder Personen.",
    "What someone can do is set for each person now, so change it under People.":
        "Wat iemand mag, stel je nu per persoon in, dus wijzig het onder Personen.",
    "Someone must be able to change Settings, people and devices, so give that right to another person first.":
        "Iemand moet Instellingen, personen en apparaten kunnen wijzigen, dus geef dat recht eerst aan iemand anders.",
    "This is the last device that can change Settings, people and devices, so give that right to another connected person first.":
        "Dit is het laatste apparaat dat Instellingen, personen en apparaten kan wijzigen, dus geef dat recht eerst aan een andere persoon met een verbonden apparaat.",
    "A library manager has to approve this first: {label}.":
        "Een bibliotheekbeheerder moet dit eerst goedkeuren: {label}.",
    "Approved.": "Goedgekeurd.",
    "That can't be done just now, so try again later.": "Dat kan nu niet, dus probeer het later opnieuw.",
    "That request has been answered already.": "Dat verzoek is al beantwoord.",
    "That request is being approved just now.": "Dat verzoek wordt net goedgekeurd.",
    "Download new episodes of {title} by themselves": "Nieuwe afleveringen van {title} vanzelf downloaden",
    "{new} instead of {old}": "{new} in plaats van {old}",
    "Download {title} when it's out": "{title} downloaden zodra hij uit is",
    "Missing episodes of {title}": "Ontbrekende afleveringen van {title}",
    "Missing episodes of every show": "Ontbrekende afleveringen van alle series",
    "{n} show to follow": "{n} serie om te volgen",
    "{n} shows to follow": "{n} series om te volgen",
    # app/services/profiles.py, app/ui/people.py, app/ui/people_dialogs.py (people)
    "Type a name": "Typ een naam",
    "Use at most {count} characters": "Gebruik hoogstens {count} tekens",
    "Someone is called {name} already": "Er heet al iemand {name}",
    "That person isn't there any more": "Die persoon is er niet meer",
    "The last person can't be removed": "De laatste persoon kan niet weg",
    "Me": "Ik",
    "Someone": "Iemand",
    "{person} asks to download {title}": "{person} vraagt om {title} te downloaden",
    "{person} asks to follow {title}": "{person} vraagt om {title} te volgen",
    "{person} has a request: {label}": "{person} heeft een verzoek: {label}",
    "Answer it on a manager's device.": "Beantwoord het op het apparaat van een beheerder.",
    "＋ Add a person…": "＋ Persoon toevoegen…",
    "✎ Rename or change colour…": "✎ Naam of kleur wijzigen…",
    "🗑 Remove a person…": "🗑 Persoon verwijderen…",
    "Now showing {name}'s list": "Je ziet nu de lijst van {name}",
    "Add a person": "Persoon toevoegen",
    "They start with an empty list. Downloads and settings are shared.":
        "Deze persoon begint met een lege lijst. Downloads en instellingen worden gedeeld.",
    "Rename or change colour": "Naam of kleur wijzigen",
    "Remove a person": "Persoon verwijderen",
    "Who do you want to remove?": "Wie wil je verwijderen?",
    "Remove {name}? Their followed series and watchlist are removed. Downloads stay.":
        "{name} verwijderen? De gevolgde series en de kijklijst gaan weg. Downloads blijven.",
    "Colour": "Kleur",
    # ("Add" and "Remove": Forge's catalog has them, app/i18n_nl_forge.py.)
    # app/ui/welcome_dialog.py (people)
    "Who uses AirGrabber?": "Wie gebruikt AirGrabber?",
    "Each person gets their own followed series, watchlist and calendar. Downloads and settings are shared.":
        "Iedereen krijgt eigen gevolgde series, een eigen kijklijst en kalender. Downloads en instellingen worden gedeeld.",
    "Your name": "Je naam",
    "＋ Add another person": "＋ Nog iemand toevoegen",
    # app/whats_new.py
    "A download caught hiding a program is never fetched again, not even through its magnet link.":
        "Een download die een verstopt programma bleek te bevatten, wordt nooit meer opgehaald, ook niet via zijn magnetlink.",
    "Magnet links now reach Download Station on a Synology NAS.":
        "Magnetlinks komen nu aan bij Download Station op een Synology-NAS.",
    "Library: a long title no longer makes its card taller than the others.":
        "Bibliotheek: een lange titel maakt zijn kaart niet meer hoger dan de andere.",
    "Settings › Pages › Spotlight can hide the spotlight: only the top row with search and the buttons stays.":
        "Instellingen › Pagina's › Spotlight kan de spotlight verbergen: alleen de bovenste rij met zoeken en de knoppen blijft.",
    "The mini player stops growing at a sensible size and sits flush against the edge of the screen.":
        "De minispeler groeit niet verder dan een redelijke maat en sluit precies aan op de rand van het scherm.",
    "Pausing with the space bar shows the pause sign, also while the controls are hidden.":
        "Pauzeren met de spatiebalk toont het pauzeteken, ook als de knoppen verborgen zijn.",
    "The mini player button has a new icon.": "De knop van de minispeler heeft een nieuw pictogram.",
    "The player has its own name and look: Beam.": "De speler heeft een eigen naam en uiterlijk: Beam.",
    "Beam's controls and pop-ups are see-through glass with a warm orange touch.":
        "De bediening en pop-ups van Beam zijn doorzichtig glas met een warm oranje accent.",
    "Find subtitles… now also works for a video you opened from Windows Explorer.":
        "Ondertitels vinden… werkt nu ook voor een video die je vanuit Windows Verkenner opende.",
    "Settings › Torrent program can use qBittorrent instead of another program, such as Deluge, so Downloads follows them.":
        "Instellingen › Torrentprogramma kan qBittorrent gebruiken in plaats van bijv. Deluge, zodat Downloads ze volgt.",
    "Video tools are now a fixed ffmpeg release; if Windows' Smart App Control still blocks them, AirGrabber says so once.":
        "Videohulpmiddelen zijn nu een vaste ffmpeg-versie; blokkeert Slim app-beheer ze toch, dan zegt AirGrabber dat één keer.",
    "Your shows on a tablet: this week's episodes, the shows you follow and what's still missing.":
        "Je series op een tablet: de afleveringen van deze week, de series die je volgt en wat er nog ontbreekt.",
    "From the tablet you follow or stop following a show, switch its automatic downloads and fetch what's missing.":
        "Vanaf de tablet volg je een serie of stop je ermee, zet je de automatische downloads aan of uit en haal je op wat ontbreekt.",
    "To see it, update the app on your tablet once it offers its new version.":
        "Werk daarvoor de app op je tablet bij zodra die de nieuwe versie aanbiedt.",
    "Magnet downloads are now watched while they run, also on your NAS's torrent program.":
        "Magnetdownloads worden nu in de gaten gehouden terwijl ze lopen, ook in het torrentprogramma op je NAS.",
    "One that turns out to hold a program is removed with its files, and that release is never used again.":
        "Blijkt er een programma in te zitten, dan wordt hij met zijn bestanden verwijderd en wordt die release nooit meer gebruikt.",
    "AirGrabber then tells you, and fetches the episode or film again from another release.":
        "AirGrabber laat het je dan weten en haalt de aflevering of film opnieuw op via een andere release.",
    "Player: Clearer voices (D), a brighter picture (L) and a sleep timer (T).":
        "Speler: Duidelijkere stemmen (D), een helderder beeld (L) en een slaaptimer (T).",
    "Player: media keys work, the taskbar preview has ⏮ ⏯ ⏭, and ? shows all the keys.":
        "Speler: mediatoetsen werken, het taakbalkvoorbeeld heeft ⏮ ⏯ ⏭, en ? toont alle toetsen.",
    "Player: it pauses when the PC locks or your headset is unplugged.":
        "Speler: hij pauzeert als de pc vergrendelt of je headset wordt losgekoppeld.",
    "Player: chapters on the timeline (Page Up / Page Down), the time it ends, and the subtitle size.":
        "Speler: hoofdstukken op de tijdlijn (Page Up / Page Down), hoe laat hij afloopt, en de grootte van ondertitels.",
    "Player: hold the mouse on the picture for 2× speed, volume up to 150%, and Skip credits for films.":
        "Speler: houd de muis ingedrukt op het beeld voor 2× snelheid, volume tot 150%, en aftiteling overslaan bij films.",
    "Torrents that Download Station called invalid are now sent as a magnet link.":
        "Torrents die Download Station ongeldig noemde, gaan nu als magnetlink.",
    "MediaForge's video tools now come with AirGrabber: trailers work without switching anything on first.":
        "De videohulpmiddelen van MediaForge komen nu met AirGrabber mee: trailers werken zonder eerst iets aan te zetten.",
    "▶ Play also finds films in your library folders, and when Plex runs on this PC.":
        "▶ Afspelen vindt films ook in je bibliotheekmappen, en als Plex op deze pc draait.",
    "Plex works on more home networks, and with servers shared with you or your Plex Home.":
        "Plex werkt op meer thuisnetwerken, en met servers die met jou of je Plex Home gedeeld zijn.",
    "The main window fits smaller screens and higher zoom levels.":
        "Het hoofdvenster past op kleinere schermen en bij grotere zoomniveaus.",
    "New setups use your own Downloads folder, also when you moved it.":
        "Nieuwe installaties gebruiken je eigen map Downloads, ook als je die verplaatst hebt.",
    "A sleeping NAS now says it didn't answer in time, instead of that the file isn't there.":
        "Een slapende NAS meldt nu dat hij niet op tijd antwoordde, in plaats van dat het bestand er niet is.",
    "▶ Play and casting to a TV find Plex's films and episodes on your NAS by themselves, even without a folder set.":
        "▶ Afspelen en casten naar een tv vinden de films en afleveringen van Plex zelf op je NAS, ook zonder ingestelde map.",
    "A show's window has a ▶ on each episode, and its ▶ Play starts the next unwatched episode straight away.":
        "Het venster van een serie heeft een ▶ bij elke aflevering, en ▶ Afspelen start meteen de volgende niet-bekeken aflevering.",
    "Player: a double click in the mini player goes full screen, and leaving full screen goes back to the mini player.":
        "Speler: dubbelklikken in de minispeler gaat naar volledig scherm, en na volledig scherm ga je terug naar de minispeler.",
    "Episodes that are only in your folders now show their names.":
        "Afleveringen die alleen in je mappen staan, tonen nu hun naam.",
    "Player: point at the timeline and a small picture shows what happens at that moment.":
        "Speler: wijs de tijdlijn aan en een klein plaatje laat zien wat er op dat moment gebeurt.",
    "Player: pausing or playing, with a click, Space or the button, shows a sign in the middle for a moment.":
        "Speler: pauzeren of afspelen, met een klik, de spatiebalk of de knop, toont even een teken in het midden.",
    "Player: a jump back or ahead shows the time in the middle, and the volume keys or mouse wheel show the level.":
        "Speler: terug- of vooruitspringen toont de tijd in het midden; de volumetoetsen of het muiswiel tonen het niveau.",
    "Settings and MediaForge's rule window open wider, and you can drag their edges to make them bigger.":
        "Instellingen en het regelvenster van MediaForge openen breder, en je kunt ze groter maken door aan de randen te slepen.",
    "MediaForge's rules list shows the name you gave each rule; point at it to see what it takes and from where.":
        "De regellijst van MediaForge toont de naam die je elke regel gaf; wijs hem aan om te zien wat hij neemt en waarvandaan.",
    "A MediaForge rule may now watch a folder inside the folder it moves files to.":
        "Een MediaForge-regel mag nu een map in de gaten houden die in de map ligt waar hij bestanden naartoe verplaatst.",
    "Library: a calmer top, and cards are just the poster: ✓ for shows you follow, + to follow, ⬆ for low-quality films.": "Bibliotheek: rustiger kop, kaarten met alleen de poster: ✓ bij series die je volgt, + om te volgen, ⬆ bij lage kwaliteit",
    "Films stay on your watchlist after they're downloaded, with the day it happened; they're never downloaded twice.": "Films blijven na het downloaden op je kijklijst, met de dag erbij; ze worden nooit twee keer gedownload.",
    "Settings → Automatic: films you add to your watchlist only download by themselves when you tick it (off at first).": "Instellingen → Automatisch: films op je kijklijst downloaden alleen vanzelf als je dat aanvinkt (eerst uit).",
    "MediaForge asks in plain words: “You already have this film” → Keep the one I have, or Use this one instead.": "MediaForge vraagt het in gewone woorden: “Je hebt deze film al” → Houd die ik heb, of Gebruik deze in de plaats.",
    "Movies: See more under each section loads the next films.": "Films: Meer tonen onder elke rij laadt de volgende films.",
    "The ⋯ menus on cards stay open again instead of closing at once.": "De ⋯-menu's op kaarten blijven weer open in plaats van meteen te sluiten.",
    "MediaForge's progress bar now shows on every page while it renames, so you can keep browsing.":
        "De voortgangsbalk van MediaForge staat nu op elke pagina terwijl hij hernoemt, dus je kunt verder kijken.",
    "Calendar suggestions take one line each now, so many more fit on a day.":
        "Suggesties in de kalender nemen nu één regel, dus er passen er veel meer op een dag.",
    "Library: ↻ Check now reads Plex and your folders again straight away.":
        "Bibliotheek: ↻ Nu controleren leest Plex en je mappen meteen opnieuw.",
    "Something not working? Settings → Updates puts AirGrabber's logs in one file to send to whoever helps you.":
        "Werkt er iets niet? Instellingen → Updates zet de logboeken van AirGrabber in één bestand voor wie je helpt.",
    "Film dates say what they are: a clapperboard for the cinema, an arrow for the download, ~ for a guess.":
        "Filmdatums zeggen wat ze zijn: een klapbord voor de bioscoop, een pijl voor de download, ~ voor een schatting.",
    "Movies and Discover show only whole rows of posters, never half a row cut off.":
        "Films en Ontdekken tonen alleen hele rijen posters, nooit een afgesneden halve rij.",
    "A release downloaded again shows on the Downloads page again, instead of hiding under its old date.":
        "Een release die je opnieuw downloadt, staat weer op de Downloadspagina in plaats van weggestopt onder zijn oude datum.",
    "Automatic downloads try the next release when one fails, fetch a finished season as one pack, and survive a restart.":
        "Automatisch downloaden neemt bij een fout de volgende release, haalt een heel seizoen ineens en overleeft een herstart.",
    "Downloads page: speed and time left per download, and what couldn't be found automatically, with Try again.":
        "Downloadspagina: snelheid en resterende tijd per download, en wat niet automatisch gevonden werd, met Opnieuw proberen.",
    "Library: a Continue watching row at the top, and ▶ Play when you point at a card.":
        "Bibliotheek: een rij Verder kijken bovenaan, en ▶ Afspelen als je over een kaart gaat.",
    "Player keys: G/H and J/K to sync subtitles and sound, [ and ] for speed, N/P for the next or previous episode.":
        "Speler: G/H en J/K zetten ondertitels en geluid gelijk, [ en ] de snelheid, N/P de volgende of vorige aflevering.",
    "MediaForge can replace what's in your library (the old copy is moved aside) and says when a download is ready.":
        "MediaForge kan vervangen wat in je bibliotheek staat (de oude kopie gaat opzij) en zegt wanneer een download klaar is.",
    "AirGrabber opens full size, and when Plex or the NAS stops answering, it tells you within seconds.":
        "AirGrabber opent op volle grootte, en als Plex of de NAS niet meer antwoordt, hoor je dat binnen enkele seconden.",
    "Plex keeps up: carry on where you stopped, find it in Continue watching, and it counts as watched at the end.":
        "Plex blijft bij: kijk verder waar je stopte, vind het bij Verder kijken, en aan het eind telt het als gezien.",
    "Skip intro shows when Plex knows where the intro is, and the next episode starts after a short countdown.":
        "Intro overslaan verschijnt als Plex weet waar de intro zit, en na een korte aftelling start de volgende aflevering.",
    "Find subtitles right from the player, and Always pick gives you your audio and subtitle language every time.":
        "Vind ondertitels vanuit de speler; met Altijd kiezen krijg je elke keer je eigen taal voor geluid en ondertitels.",
    "Rather keep VLC? Choose it at \"Play in\" in Settings → Plex.":
        "Liever VLC houden? Kies het bij \"Afspelen in\" onder Instellingen → Plex.",
    "The player gets a mini player that stays on top (Ctrl+H, as in VLC), and plays any video from Explorer's Open with.":
        "De speler krijgt een minispeler die bovenaan blijft (Ctrl+H, als in VLC) en speelt elke video via Verkenners Openen met.",
    "The episode list shows a thin line under an episode you stopped partway through.":
        "De afleveringenlijst toont een dun lijntje onder een aflevering waarmee je halverwege stopte.",
    "Calendar: a download no longer redraws the whole calendar; only that episode's card changes.":
        "Kalender: een download tekent niet meer de hele kalender opnieuw; alleen de kaart van die aflevering verandert.",
    "Calendar: the page stays where you scrolled to while downloads finish.":
        "Kalender: de pagina blijft staan waar je naartoe scrolde terwijl downloads klaar zijn.",
    "Calendar: a show's card with every episode downloaded has its ⋯ button neatly in the corner.":
        "Kalender: bij een kaart waarvan elke aflevering gedownload is, staat de ⋯-knop netjes in de hoek.",
    "A film's window gets a Play button when the film is in Plex: it opens straight away in VLC.":
        "Het venster van een film krijgt een Afspelen-knop als de film in Plex staat: hij opent meteen in VLC.",
    "A show's window gets one too: pick an episode first, the next one you haven't watched already chosen.":
        "Het venster van een serie ook: kies eerst een aflevering, de volgende die je nog niet zag staat al klaar.",
    "If the file can't be reached from this PC, the bar at the bottom says why.":
        "Kan deze pc het bestand niet bereiken, dan zegt de balk onderaan waarom.",
    "Cards look alike everywhere now: one row of buttons, coloured labels on the poster, and Follow instead of Track.": "Kaarten zien er nu overal hetzelfde uit: één rij knoppen, gekleurde labels op de poster, en Volgen in plaats van Track.",
    "Films and shows that are in your Plex library show a small books icon on their cards, also in the search results.": "Films en series die in je Plex-bibliotheek staan, tonen een klein boekenicoon op hun kaart, ook in de zoekresultaten.",
    "Library: a film below 1080p gets an Upgrade button that lists only its 1080p and 4K releases.": "Bibliotheek: een film onder 1080p krijgt een knop Verbeteren die alleen de 1080p- en 4K-releases toont.",
    "Library: tabs and filter buttons at the top, and the time of the last Plex check at the bottom of the window.": "Bibliotheek: tabbladen en filterknoppen bovenaan, en het tijdstip van de laatste Plex-controle onderaan het venster.",
    "MediaForge: a change in the preset bar now goes for every show or film in the queue; a card's chip changes just one.": "MediaForge: een wijziging in de voorinstellingenbalk geldt nu voor elke serie of film in de wachtrij; de chip van een kaart verandert er maar één.",
    "MediaForge: while forging, the progress shows in a panel at the bottom of the page.": "MediaForge: tijdens het smeden staat de voortgang in een paneel onderaan de pagina.",
    "Opening AirGrabber while it's still closing now opens it once it has closed, instead of nothing.":
        "AirGrabber openen terwijl het nog afsluit, opent het nu zodra het is afgesloten, in plaats van niets.",
    "Quit always quits: if closing gets stuck, AirGrabber ends itself within a minute.":
        "Afsluiten sluit altijd af: blijft het afsluiten hangen, dan stopt AirGrabber zichzelf binnen een minuut.",
    "A window that fails to close properly no longer stays open, empty.":
        "Een venster dat niet goed sluit, blijft niet meer leeg openstaan.",
    "Fixed AirGrabber sometimes freezing: searches and downloads no longer hang until a restart.":
        "AirGrabber bevriest niet meer af en toe: zoeken en downloaden blijven niet meer hangen tot een herstart.",
    "One-click downloads are quicker: once a good release turns up, slow sources get only a few more seconds.":
        "Downloaden met één klik gaat sneller: zodra er een goede release is, krijgen trage bronnen nog maar een paar seconden.",
    "Each season's trailer now has its own name, ending in \"-trailer\" so Plex shows it as a trailer.":
        "De trailer van elk seizoen heeft nu een eigen naam, eindigend op \"-trailer\", zodat Plex hem als trailer toont.",
    "Settings, Plex: a table of what AirGrabber does with and without Plex.":
        "Instellingen, Plex: een tabel van wat AirGrabber doet met en zonder Plex.",
    "Settings: reinstall qBittorrent, as a repair that keeps everything or as a clean start.":
        "Instellingen: installeer qBittorrent opnieuw, als herstel dat alles houdt of als schone start.",
    "MediaForge's queue puts a thin divider between seasons, since each season goes to its own folder.":
        "De wachtrij van MediaForge zet een dunne lijn tussen seizoenen, want elk seizoen gaat naar een eigen map.",
    "A season's trailer is searched with its season, so Season 4's folder doesn't get the show's first trailer.":
        "Een seizoenstrailer wordt gezocht met het seizoen erbij, zodat seizoen 4 niet de eerste trailer van de serie krijgt.",
    "A folder holding several seasons gets the show's own trailer.":
        "Een map met meerdere seizoenen krijgt de trailer van de serie zelf.",
    "A Library page shows your shows and films from Plex as posters: follow a show there, or see its gaps.":
        "Een bibliotheekpagina toont je series en films uit Plex als posters: volg daar een serie of zie waar gaten zitten.",
    "MediaForge: a file it isn't sure about joins the other files of the same show.":
        "MediaForge: een bestand waar het niet zeker van is, sluit aan bij de andere bestanden van dezelfde serie.",
    "An episode's new name always says which episode it is, whatever preset names it.":
        "De nieuwe naam van een aflevering zegt altijd welke aflevering het is, welke voorinstelling ook hernoemt.",
    "MediaForge checks each renamed video and warns when its audio is a dub or its picture smaller than its name says.":
        "MediaForge controleert elke hernoemde video: een waarschuwing bij een nagesynchroniseerd geluid of een kleiner beeld.",
    "Downloads: block a fake release's group, swap a download that stops moving, and wait a while after an episode airs.":
        "Downloads: blokkeer de groep van een nep-release, vervang een download die vastloopt en wacht even na de uitzending.",
    "Plex: find the gaps in your seasons, and after MediaForge moves files Plex scans just that folder.":
        "Plex: zoek de gaten in je seizoenen, en na een verplaatsing door MediaForge scant Plex alleen die map.",
    "MediaForge's + Folder menu fixes your library and finds duplicates; it gets the trailer tools by itself.":
        "Het menu + Map van MediaForge knapt je bibliotheek op en zoekt dubbele bestanden; trailerhulpmiddelen haalt het zelf.",
    "Tray: today's episodes, download progress and a pause. Settings: a search box and larger text.":
        "Systeemvak: de afleveringen van vandaag, downloadvoortgang en een pauze. Instellingen: een zoekvak en grotere tekst.",
    "Season progress on a show's page, picks like your shows in Discover, undo after removing a show, Sonarr import.":
        "Seizoensvoortgang bij een serie, tips zoals je series in Ontdekken, verwijderen ongedaan maken en Sonarr-import.",
    "The rolling week shows what's coming up: under the days, the next episode of each of your shows.":
        "De doorlopende week toont wat eraan komt: onder de dagen de volgende aflevering van elke serie.",
    "The number on MediaForge now counts every file waiting in the queue, not only those that need you.":
        "Het getal op MediaForge telt nu elk bestand dat in de wachtrij staat, niet alleen wat jou nodig heeft.",
    "Settings, Naming: remembered matches moved to a small window of their own.":
        "Instellingen, Naamgeving: onthouden keuzes staan nu in een eigen klein venster.",
    "LostFilm's Russian releases are always skipped.":
        "Russische releases van LostFilm worden altijd overgeslagen.",
    "A torrent is read before it downloads: one holding a program, like a fake episode.exe, is refused.":
        "Een torrent wordt gelezen voor hij start: een met een programma, zoals een nep-aflevering.exe, wordt geweigerd.",
    "Calendar cards show ✓ In Plex and ✓ Downloaded, and keep them after a restart or an update.":
        "Kalenderkaarten tonen ✓ In Plex en ✓ Gedownload, ook na een herstart of update.",
    "A small loader in the footer shows while AirGrabber reads your Plex.":
        "Een kleine lader onderaan toont wanneer AirGrabber je Plex leest.",
    "MediaForge has a ↻ to look for new downloads now, and looks by itself when you open it.":
        "MediaForge heeft een ↻ om meteen naar nieuwe downloads te zoeken, en zoekt zelf als je het opent.",
    "A season pack no longer counts for episodes that came out after you downloaded it.":
        "Een seizoenspakket telt niet meer voor afleveringen die later zijn uitgekomen.",
    "MediaForge has an Auto and Manual switch: in Auto the preset bar stays out of the way.":
        "MediaForge heeft een schakelaar Auto en Handmatig: in Auto blijft de voorinstellingenbalk uit beeld.",
    "A rolling week for the calendar, with today in the middle: Settings, Looks, Calendar view.":
        "Een doorlopende week voor de kalender, met vandaag in het midden: Instellingen, Uiterlijk, Kalenderweergave.",
    "Season packs are judged by your episode size times the season's episodes.":
        "Seizoenspakketten worden beoordeeld op je afleveringsgrootte maal het aantal afleveringen.",
    "The movie watchlist is sorted by release date.":
        "De film-watchlist staat op releasedatum.",
    "A click on the main window closes info panels and search results.":
        "Een klik op het hoofdvenster sluit infopanelen en zoekresultaten.",
    "The pages take a tint of your accent colour, and the top fades out more softly.":
        "De pagina's krijgen een tint van je accentkleur, en de bovenkant loopt zachter uit.",
    "The main menu moved to the top, with each page's own buttons on one row under it.":
        "Het hoofdmenu staat nu bovenaan, met de knoppen van elke pagina op één rij eronder.",
    "The calendar's date sits between two new arrows; click the date to go back to today.":
        "De datum van de kalender staat tussen twee nieuwe pijlen; klik op de datum om terug te gaan naar vandaag.",
    "A series' trailer button follows the season you view; Discover shows and filters by streaming service.":
        "De trailerknop van een serie volgt het seizoen dat je bekijkt; Ontdekken toont en filtert op streamingdienst.",
    "MediaForge's History keeps 500 runs and has a search; a warning about a folder now opens the setting.":
        "De geschiedenis van MediaForge bewaart 500 keer en kun je doorzoeken; een mapwaarschuwing opent nu de instelling.",
    "MediaForge: Choose… on every show and film; new options for quality in the name, NFO files and backgrounds.":
        "MediaForge: Kiezen… bij elke serie en film; nieuwe opties voor kwaliteit in de naam, NFO-bestanden en achtergronden.",
    "From now on, if an update won't start AirGrabber goes back by itself; Settings offers the way back too.":
        "Start een update voortaan niet, dan gaat AirGrabber vanzelf terug; ook in Instellingen kun je teruggaan.",
    "The calendar now also suggests shows from streaming services like Netflix and Disney+.":
        "De kalender stelt nu ook series voor van streamingdiensten zoals Netflix en Disney+.",
    "Calendar cards say where a show airs, like \"S03E05 · Netflix\".":
        "Kaarten op de kalender zeggen waar een serie te zien is, zoals \"S03E05 · Netflix\".",
    "Streaming suggestions come from worldwide and US services, not YouTube or Twitch.":
        "Streamingsuggesties komen van wereldwijde en Amerikaanse diensten, niet van YouTube of Twitch.",
    "Auto-rename's Trial is now called Manual.": "Proef bij Automatisch hernoemen heet nu Handmatig.",
    "On Manual, downloads MediaForge finds wait in the queue until you forge them.":
        "Op Handmatig wachten downloads die MediaForge vindt in de wachtrij tot je op Forge klikt.",
    "Downloads that finished while AirGrabber was closed now show up about a minute after opening.":
        "Downloads die klaar kwamen terwijl AirGrabber dicht was, verschijnen nu ongeveer een minuut na het openen.",
    "New preset extra: Move to library folder sends forged files to your Series or Movies folder.":
        "Nieuwe extra voor voorinstellingen: Naar bibliotheekmap verplaatsen zet geforgede bestanden in je map Series of Films.",
    "Series (Folder) and Movie (Folder) have it on; turn it off to rename files where they are.":
        "Series (Folder) en Movie (Folder) hebben het aan; zet het uit om bestanden te hernoemen waar ze staan.",
    "The queue now says for each show or film whether its files will move or stay.":
        "De wachtrij zegt nu per serie of film of de bestanden verplaatst worden of blijven staan.",
    "The format box shows every code with what it gives, and examples you can click to use.":
        "Het opmaakvak toont elke code met wat die geeft, en voorbeelden die je met een klik gebruikt.",
    "New format codes: y for the year, and sxe for the 1x02 style.":
        "Nieuwe opmaakcodes: y voor het jaar, en sxe voor de stijl 1x02.",
    "History is behind the 🕘 next to Settings.": "Geschiedenis zit achter de 🕘 naast Instellingen.",
    "MediaForge now has AirGrabber's colours.": "MediaForge heeft nu de kleuren van AirGrabber.",
    "Auto-rename moved to Settings, and there is now one Settings window for everything.":
        "Automatisch hernoemen staat nu in Instellingen, en er is één venster met alle instellingen.",
    "Subtitles are part of MediaForge now, and prefer the release of your file's original name.":
        "Ondertitels horen nu bij MediaForge en passen beter: bij de release van de oorspronkelijke bestandsnaam.",
    "New setting: remove files from the queue after they're forged.":
        "Nieuwe instelling: bestanden na het forgen uit de wachtrij halen.",
    "Ignored files and folders that are gone drop off the Ignored list by themselves.":
        "Genegeerde bestanden en mappen die weg zijn, verdwijnen vanzelf uit de lijst Genegeerd.",
    "The show window always has a season's download buttons, also when it's already in Plex.":
        "Het serievenster heeft altijd de downloadknoppen van een seizoen, ook als het al in Plex staat.",
    "MediaForge's format codes are now buttons: click one to add it to the format.":
        "De codes voor de opmaak in MediaForge zijn nu knoppen: klik erop om ze aan de opmaak toe te voegen.",
    "MediaForge's Ignored list shows just the names; hover over one for its whole path.":
        "De lijst Genegeerd in MediaForge toont alleen de namen; wijs er een aan voor het hele pad.",
    "New here? \"Let's get started\" lets you pick a few current series to follow in one go.":
        "Nieuw hier? Met \"Aan de slag\" kies je in één keer een paar actuele series om te volgen.",
    "It opens from the empty calendar or from My shows (+ Pick shows…).":
        "Je opent het vanaf de lege kalender of vanuit Mijn series (+ Series kiezen…).",
    "MediaForge's \"Which show is this?\" has a search box for when none of its suggestions is right.":
        "MediaForge's \"Welke serie is dit?\" heeft een zoekvak voor als geen van de voorstellen klopt.",
    "Connect Plex in Settings → Plex: what's in your Plex libraries counts as something you already have.":
        "Koppel Plex via Instellingen → Plex: wat in je Plex-bibliotheken staat, telt als iets wat je al hebt.",
    "Episodes in Plex are no longer missing, and automatic downloads skip episodes and films you have in Plex.":
        "Afleveringen in Plex ontbreken niet meer, en automatische downloads slaan afleveringen en films in Plex over.",
    "A quiet ✓ \"In Plex\" shows on those episodes and films.":
        "Een rustig ✓ \"In Plex\" staat bij die afleveringen en films.",
    "Without Plex, AirGrabber no longer marks what you have or what you're missing.":
        "Zonder Plex markeert AirGrabber niet meer wat je hebt of wat je mist.",
    "The Downloads page now shows everything in your torrent program, also what you added there yourself.":
        "De Downloads-pagina toont nu alles uit je torrentprogramma, ook wat je daar zelf hebt toegevoegd.",
    "Pause, resume or remove a download from its ⋯ menu; AirGrabber never deletes your files.":
        "Pauzeer, hervat of verwijder een download via het ⋯-menu; AirGrabber verwijdert nooit je bestanden.",
    "A damaged or wrong .torrent file is no longer sent to your torrent program.":
        "Een beschadigd of verkeerd .torrent-bestand gaat niet meer naar je torrentprogramma.",
    "Search again right in the search results window, and click the logo to go back to the calendar.":
        "Zoek opnieuw in het venster met zoekresultaten, en klik op het logo om terug te gaan naar de kalender.",
    "A calmer calendar: no suggestions in past weeks, and \"+ Track\" no longer reloads the page.":
        "Een rustigere kalender: geen suggesties in voorbije weken, en \"+ Volgen\" laadt de pagina niet meer opnieuw.",
    "MediaForge's Ignore menu stays open when you click it.":
        "Het Negeren-menu van MediaForge blijft nu open als je erop klikt.",
    "Everyone at home can have their own series, watchlist and calendar: click your name at the top right.":
        "Iedereen thuis kan eigen series, een eigen kijklijst en kalender hebben: klik rechtsboven op je naam.",
    "Downloads now wait in a queue: click a whole season and close the window; the Downloads page shows what's waiting.":
        "Downloads wachten nu in een wachtrij: klik een heel seizoen aan en sluit het venster, de Downloads-pagina toont wat er wacht.",
    "Each season has a \"Whole season\" button that looks for a season pack first.":
        "Elk seizoen heeft een knop \"Hele seizoen\" die eerst een seizoenspakket zoekt.",
    "MediaForge has its own Settings (⚙), and every item in its queue can have its own preset.":
        "MediaForge heeft eigen instellingen (⚙), en elk item in de wachtrij kan een eigen voorinstelling krijgen.",
    "Ignore keeps a file or folder out of MediaForge's Auto-rename, which now only renames videos whose name matches.":
        "Met Negeren blijft een bestand of map buiten automatisch hernoemen in MediaForge, dat nu alleen video's met een kloppende naam hernoemt.",
    "AirGrabber opens on the calendar, and a series opened from search comes to the front.":
        "AirGrabber opent op de kalender, en een serie die je uit de zoekresultaten opent komt naar voren.",
    "MediaForge is now part of AirGrabber: open it with the 🔨 button, from the tray or from the Start menu.":
        "MediaForge zit nu in AirGrabber: open het met de 🔨-knop, vanuit het systeemvak of vanuit het Startmenu.",
    "Your old MediaForge's presets, folders and history come along the first time you open it.":
        "De voorinstellingen, mappen en geschiedenis van je oude MediaForge komen mee als je het de eerste keer opent.",
    "Right-click files in Explorer to rename them, and let MediaForge rename AirGrabber's downloads by itself.":
        "Klik met rechts op bestanden in Verkenner om ze te hernoemen, en laat MediaForge AirGrabbers downloads zelf hernoemen.",
    "The Downloads page shows where a download ended up, and its subtitles move along with it.":
        "De pagina Downloads laat zien waar een download is beland, en de ondertitels verhuizen mee.",
    "Trailers now play in their own window for more videos, with a Fill button against black bars.":
        "Trailers spelen nu vaker in hun eigen venster, met een knop Vullen tegen zwarte balken.",
    "The Series / Movies switch is bigger and moved down, next to Calendar, Discover and Tracked.":
        "De schakelaar Series / Films is groter en staat nu lager, naast Kalender, Ontdekken en Mijn series.",
    "The top bar keeps just the logo and the search, so it looks calmer.":
        "De bovenbalk houdt alleen het logo en het zoekveld over, zodat hij rustiger oogt.",
    "The switch stays in the same place on every page, so nothing jumps when you switch.":
        "De schakelaar staat op elke pagina op dezelfde plek, zodat er niets verspringt als je wisselt.",
    "Save a backup of your shows, watchlist and settings, and load it on a new PC (Settings → Backup).":
        "Bewaar een back-up van je series, kijklijst en instellingen en laad die op een nieuwe pc (Instellingen → Back-up).",
    "Films can go to their own folder: fill in Films folder in Settings → Where downloads go.":
        "Films kunnen naar een eigen map: vul Map voor films in bij Instellingen → Waar downloads naartoe gaan.",
    "The releases list marks the one ⬇ Auto would pick with ★ and shows how fast each will download.":
        "De lijst met releases markeert met ★ welke ⬇ Auto zou kiezen en toont hoe snel elke release downloadt.",
    "Trailers now play in their own AirGrabber window instead of the browser.":
        "Trailers spelen nu af in een eigen AirGrabber-venster in plaats van in de browser.",
    "A clearer top bar and info screen: bigger poster, calmer episode marks, softer fades.":
        "Een duidelijkere bovenbalk en infoscherm: grotere poster, rustigere afleveringslabels, zachtere overgangen.",
    "Saturdays in the calendar get suggestions too.":
        "Ook de zaterdagen in de kalender krijgen nu suggesties.",
    "A new top bar with a spotlight on tonight's episodes or new films; click it to open the title.":
        "Een nieuwe bovenbalk met een spotlight op de afleveringen van vanavond of nieuwe films; klik erop om de titel te openen.",
    "The info screen and the releases are now one window: pick a release right beside the info.":
        "Het infoscherm en de releases zijn nu één venster: kies een release direct naast de info.",
    "Choose how the info screen looks in Settings → Looks: side by side or with tabs.":
        "Kies in Instellingen → Uiterlijk hoe het infoscherm eruitziet: naast elkaar of met tabbladen.",
    "Pick one of ten accent colours in Settings → Looks or during setup.":
        "Kies een van tien accentkleuren in Instellingen → Uiterlijk of tijdens het instellen.",
    "Pop-up windows lost their title bar: drag them anywhere and close them with the round ✕.":
        "Pop-upvensters hebben geen titelbalk meer: sleep ze waarheen je wilt en sluit ze met het ronde ✕.",
    "The calendar fills each week with suggestions up to the height of its busiest day.":
        "De kalender vult elke week met suggesties tot de hoogte van de drukste dag.",
    "After installing qBittorrent, AirGrabber now sets Windows to open downloads with it, so you don't have to.":
        "Na het installeren van qBittorrent laat AirGrabber Windows downloads er nu zelf mee openen.",
    "AirGrabber never does this when you already use another torrent program.":
        "AirGrabber doet dit nooit als je al een ander torrentprogramma gebruikt.",
    "\"Clear finished\" also clears downloads your torrent program no longer has.":
        "\"Voltooide wissen\" wist ook downloads die je torrentprogramma niet meer heeft.",
    "An episode now counts as missing one day after it airs; until then it's marked New.":
        "Een aflevering telt nu pas een dag na uitzending als ontbrekend; tot dan staat er Nieuw.",
    "Quieter download buttons: ⬇ Auto picks the best release, ☰ Choose… lets you pick, ↻ Again downloads it again.":
        "Rustigere downloadknoppen: ⬇ Auto kiest de beste release, ☰ Kiezen… laat je zelf kiezen, ↻ Opnieuw downloadt nog eens.",
    "Get subtitles yourself with CC ▾, and choose when and which kind in Settings → Subtitles.":
        "Haal zelf ondertitels op met CC ▾, en kies wanneer en welke soort in Instellingen → Ondertitels.",
    "The Downloads page can filter, clear finished downloads and open a download's folder.":
        "De pagina Downloads kan filteren, voltooide downloads wissen en de map van een download openen.",
    "Installing qBittorrent and Prowlarr works when the Microsoft Store can't be reached, or says why it didn't.":
        "qBittorrent en Prowlarr installeren lukt ook als de Microsoft Store onbereikbaar is, of AirGrabber zegt waarom niet.",
    "The airdates.tv import finds more shows and names any it couldn't add; right-click a text box to paste.":
        "De import van airdates.tv vindt meer series en noemt de series die niet lukten; klik met rechts in een tekstvak om te plakken.",
    "New installs come with qBittorrent: downloads start without a pop-up, and the Downloads page shows their progress.":
        "Nieuwe installaties krijgen qBittorrent erbij: downloads starten zonder pop-up en de pagina Downloads toont hoe ver ze zijn.",
    "Already use qBittorrent? Set it up for AirGrabber in Settings → Where downloads go.":
        "Gebruik je qBittorrent al? Stel het in voor AirGrabber via Instellingen → Waar downloads naartoe gaan.",
    "qBittorrent gets AirGrabber's look (light or dark like Windows) when set up; switch it in Settings → Where downloads go.":
        "qBittorrent krijgt het uiterlijk van AirGrabber (licht of donker zoals Windows) als AirGrabber het instelt; aan of uit via Instellingen → Waar downloads naartoe gaan.",
    "Click a series or film for its new info screen: a big picture, the trailer, the cast and the full story.":
        "Klik op een serie of film voor het nieuwe infoscherm: een grote foto, de trailer, de cast en het hele verhaal.",
    "Settings → Looks shows a real card at the size you pick.":
        "Instellingen → Uiterlijk toont een echte kaart op de grootte die je kiest.",
    "Quick setup chooses the look, download quality, card size and language in one go (Settings → Looks).":
        "Snel instellen kiest het uiterlijk, de downloadkwaliteit, de kaartgrootte en de taal in één keer (Instellingen → Uiterlijk).",
    "My shows can be sorted (A–Z, next episode, latest download) and filtered (missing episodes, Auto on, ended).":
        "Mijn series kun je sorteren (A–Z, volgende aflevering, laatste download) en filteren (ontbrekende afleveringen, Auto aan, afgelopen).",
    "A new Downloads page shows how far along your downloads are on your NAS.":
        "Een nieuwe pagina Downloads toont hoe ver je downloads op je NAS zijn.",
    "The calendar marks the episodes you still need, and shows several episodes of one show on the same day as one card.":
        "De kalender markeert de afleveringen die je nog nodig hebt, en toont meerdere afleveringen van een serie op dezelfde dag als één kaart.",
    "Filter Movies and Discover by genre.": "Filter Films en Ontdekken op genre.",
    "AirGrabber now speaks Dutch too, and there's a light theme.":
        "AirGrabber spreekt nu ook Nederlands, en er is een licht thema.",
    "Shortcuts: Ctrl+F to search, F5 to refresh the page, Esc to close a window.":
        "Sneltoetsen: Ctrl+F om te zoeken, F5 om de pagina te vernieuwen, Esc om een venster te sluiten.",
    "What's new in {app} {version}": "Nieuw in {app} {version}",
    # app/ui/get_started.py, the empty calendar's box, My shows' "+ Pick shows…"
    "Let's get started": "Aan de slag",
    "Click the series you watch. Their new episodes show up on your calendar.":
        "Klik de series aan die je kijkt. Hun nieuwe afleveringen verschijnen in je kalender.",
    "Looking for another show? Type its name…": "Zoek je een andere serie? Typ de naam…",
    "Loading…": "Laden…",
    "Couldn't load this list.": "Kon deze lijst niet laden.",
    "No shows in this list.": "Geen series in deze lijst.",
    "Nothing chosen yet": "Nog niets gekozen",
    "Following…": "Bezig met volgen…",
    "Popular now": "Nu populair",
    "On the air": "Nu op tv",
    "Coming soon": "Binnenkort",
    "{n} show chosen": "{n} serie gekozen",
    "{n} shows chosen": "{n} series gekozen",
    "Follow {n} show": "{n} serie volgen",
    "Follow {n} shows": "{n} series volgen",
    "Couldn't follow: {names}": "Kon niet volgen: {names}",
    'Results for "{query}"': 'Resultaten voor "{query}"',
    "You don't follow any shows yet": "Je volgt nog geen series",
    "Pick a few series and their new episodes appear here.":
        "Kies een paar series en hun nieuwe afleveringen verschijnen hier.",
    "Pick shows to follow…": "Kies series om te volgen…",
    "+ Pick shows…": "+ Series kiezen…",
    # The phone connection (app/services/phone)
    "AirGrabber couldn't read that request, so try again or update the AirGrabber app.":
        "AirGrabber kon dat verzoek niet lezen, dus probeer het opnieuw of werk de AirGrabber-app bij.",
    "This phone isn't connected to AirGrabber any more, so connect it again from AirGrabber's Settings.":
        "Deze telefoon is niet meer verbonden met AirGrabber, dus verbind hem opnieuw via de instellingen van AirGrabber.",
    "AirGrabber doesn't know that request, so update AirGrabber here and the app on your phone.":
        "AirGrabber kent dat verzoek niet, dus werk AirGrabber hier en de app op je telefoon bij.",
    "Something went wrong in AirGrabber, so try again in a moment.":
        "Er ging iets mis in AirGrabber, dus probeer het zo opnieuw.",
    "Windows wouldn't give the phone connection a network port, so restart your PC and try again.":
        "Windows gaf de telefoonverbinding geen netwerkpoort, dus start je pc opnieuw op en probeer het nog eens.",
    "Windows treats this network as public, so your phone can't reach this PC: in Windows' Settings → Network & internet, open this network's properties and choose Private network.":
        "Windows behandelt dit netwerk als openbaar, dus je telefoon kan deze pc niet bereiken: open in Windows-instellingen → Netwerk en internet de eigenschappen van dit netwerk en kies Particulier netwerk.",
    "Windows Firewall is blocking “Python” (that's AirGrabber), so your phone can't reach this PC: in Windows Security → Firewall & network protection → Allow an app through firewall, tick “Python” for Private networks.":
        "Windows Firewall blokkeert “Python” (dat is AirGrabber), dus je telefoon kan deze pc niet bereiken: vink in Windows-beveiliging → Firewall- en netwerkbeveiliging → Een app toestaan via firewall “Python” aan voor particuliere netwerken.",
    "AirGrabber's player links aren't running right now, so try again in a moment.":
        "De afspeellinks van AirGrabber werken nu even niet, dus probeer het zo nog eens.",
    "AirGrabber couldn't start the phone connection, so restart AirGrabber and try again.":
        "AirGrabber kon de telefoonverbinding niet starten, dus start AirGrabber opnieuw en probeer het nog eens.",
    "Another program is in the way of the phone connection, so your phone may not find this PC when its address changes: restart your PC to fix it.":
        "Een ander programma zit de telefoonverbinding in de weg, dus je telefoon vindt deze pc misschien niet als zijn adres verandert: start je pc opnieuw op om dit op te lossen.",
    "AirGrabber had to replace its security certificate, so phones connected earlier won't connect any more: connect each of them again.":
        "AirGrabber moest zijn beveiligingscertificaat vervangen, dus eerder verbonden telefoons maken geen verbinding meer: verbind ze allemaal opnieuw.",
    "AirGrabber couldn't install what the phone connection needs, so check your internet connection: it tries again when you start it tomorrow.":
        "AirGrabber kon niet installeren wat de telefoonverbinding nodig heeft, dus controleer je internetverbinding: het probeert het opnieuw als je het morgen start.",
    "The phone connection isn't running, so turn it on first.":
        "De telefoonverbinding staat niet aan, dus zet hem eerst aan.",
    "This PC isn't on a home network, so connect it to the same network as your phone and try again.":
        "Deze pc zit niet op een thuisnetwerk, dus verbind hem met hetzelfde netwerk als je telefoon en probeer het opnieuw.",
    "That code has expired or was already used, so show a new code in AirGrabber's Settings and scan that one.":
        "Die code is verlopen of al gebruikt, dus toon een nieuwe code in de instellingen van AirGrabber en scan die.",
    "AirGrabber couldn't read that code, so scan it again.":
        "AirGrabber kon die code niet lezen, dus scan hem opnieuw.",
    "Phone": "Telefoon",
    "This PC": "Deze pc",
    # app/services/phone/manage.py
    "That device isn't connected to AirGrabber any more.":
        "Dat apparaat is niet meer met AirGrabber verbonden.",
    "Phone connection": "Telefoonverbinding",
    "Windows may ask whether “Python” may use your network: that's AirGrabber, so choose Allow.":
        "Windows vraagt misschien of “Python” je netwerk mag gebruiken: dat is AirGrabber, dus kies Toestaan.",
    "AirGrabber's library is Plex now, so pull down to refresh.":
        "De bibliotheek van AirGrabber is nu Plex, dus trek omlaag om te vernieuwen.",
    "That isn't in your folders any more, so refresh the list.":
        "Dat staat niet meer in je mappen, dus ververs de lijst.",
    "AirGrabber isn't connected to Plex, so connect Plex in AirGrabber on your PC.":
        "AirGrabber is niet met Plex verbonden, dus koppel Plex in AirGrabber op je pc.",
    "Connect a phone": "Telefoon verbinden",
    "On {phone}": "Op {phone}",
    "Last heard from this phone: {when}.": "Laatst gehoord van deze telefoon: {when}.",
    "Not heard from this phone yet. It checks in when the AirGrabber app is open at home.": "Nog niets gehoord van deze telefoon. Hij meldt zich als de AirGrabber-app thuis openstaat.",
    "Waiting to go": "Wacht om te gaan",
    "The phone copies these from Plex the next time the AirGrabber app is open at home.": "De telefoon kopieert deze uit Plex zodra de AirGrabber-app weer thuis openstaat.",
    "On the phone": "Op de telefoon",
    "Nothing on this phone yet. Send episodes and films from the Library page.": "Nog niets op deze telefoon. Stuur afleveringen en films vanaf de pagina Bibliotheek.",
    "Copying {percent}%": "Kopiëren {percent}%",
    "Couldn't copy": "Kopiëren mislukt",
    "Being removed": "Wordt verwijderd",
    # app/services/phone/copies.py
    "This PC can't make phone-sized copies.": "Deze pc kan geen telefoonformaat-kopieën maken.",
    "Plex doesn't have this film any more.": "Plex heeft deze film niet meer.",
    "This film isn't in your folders any more.": "Deze film staat niet meer in je mappen.",
    "This film is already small enough for the phone.": "Deze film is al klein genoeg voor de telefoon.",
    "There isn't enough free space on this PC to make the copy.":
        "Er is niet genoeg vrije ruimte op deze pc om de kopie te maken.",
    "Your PC couldn't get the film from Plex.": "Je pc kon de film niet uit Plex halen.",
    "This film is in Dolby Vision only, and a phone-sized copy would get its colours wrong.":
        "Deze film is alleen in Dolby Vision, en een telefoonkopie zou de kleuren verkeerd krijgen.",
    "Your PC couldn't convert this film.": "Je pc kon deze film niet omzetten.",
    "The phone-sized copy isn't ready yet, so wait a moment.":
        "De telefoonkopie is nog niet klaar, wacht dus even.",
    "That part of the copy doesn't exist.": "Dat deel van de kopie bestaat niet.",
    "AirGrabber has no phone-sized copy of that film, so ask for it again.":
        "AirGrabber heeft geen telefoonkopie van die film, vraag er dus opnieuw om.",
    # app/services/phone/cast_stream.py
    # app/services/media_tools.py (also said by cast_stream.py and copies.py)
    "AirGrabber is still getting its video tools (ffmpeg) for this PC, so try again in a few minutes.":
        "AirGrabber haalt de videohulpmiddelen (ffmpeg) voor deze pc nog op, probeer het dus over een paar minuten nog eens.",
    "AirGrabber couldn't get its video tools (ffmpeg) for this PC yet and tries again by itself, so try again later.":
        "AirGrabber kon de videohulpmiddelen (ffmpeg) voor deze pc nog niet ophalen en probeert het zelf opnieuw, probeer het dus later nog eens.",
    "Windows' Smart App Control blocks AirGrabber's video tools (ffmpeg), so video details, trailers, phone-sized copies and cast sound are off.":
        "Slim app-beheer van Windows blokkeert de videohulpmiddelen (ffmpeg) van AirGrabber, dus videogegevens, trailers, kopieën op telefoonformaat en castgeluid staan uit.",
    "ffmpeg: the download doesn't hold ffmpeg and ffprobe.": "ffmpeg: de download bevat geen ffmpeg en ffprobe.",
    "The download failed.": "Het downloaden is mislukt.",
    "ffmpeg: the older copy is in use, so it's replaced later.":
        "ffmpeg: de oudere kopie is in gebruik, dus die wordt later vervangen.",
    "AirGrabber can't reach this video's file from this PC right now, so try again in a moment.":
        "AirGrabber kan het bestand van deze video nu niet bereiken vanaf deze pc, probeer het dus zo nog eens.",
    "Cancel all": "Alles annuleren",
    "Remove all": "Alles verwijderen",
    "{n} copying": "{n} wordt gekopieerd",
    "{n} couldn't copy": "{n} kon niet kopiëren",
    "What's on your phone": "Wat er op je telefoon staat",
    "What's on it…": "Wat staat erop…",
    "Send to phone": "Naar telefoon sturen",
    "The phone copies it from Plex, and what only your folders have from this PC, the next time "
    "the AirGrabber app is open at home.": "De telefoon kopieert het van Plex, en wat alleen in "
    "je mappen staat van deze pc, de volgende keer dat de AirGrabber-app thuis open is.",
    "Reading the episodes from Plex and your folders…": "Afleveringen uit Plex en je mappen "
    "lezen…",
    "Plex didn't answer, so only the episodes in your folders are listed.": "Plex antwoordde "
    "niet, dus alleen de afleveringen in je mappen staan in de lijst.",
    "Plex and your folders have no episodes of this show.": "Plex en je mappen hebben geen "
    "afleveringen van deze serie.",
    "No phone is connected": "Er is geen telefoon verbonden",
    "To": "Naar",
    "To {phone} ({person})": "Naar {phone} ({person})",
    "The phone copies it from Plex the next time the AirGrabber app is open at home.": "De telefoon kopieert het uit Plex zodra de AirGrabber-app weer thuis openstaat.",
    "The phone copies it from this PC the next time the AirGrabber app is open at home.":
        "De telefoon kopieert het van deze pc zodra de AirGrabber-app weer thuis openstaat.",
    "Already on this phone or on its way.": "Staat al op deze telefoon of is onderweg.",
    "Phone-sized: about 5 GB in 1080p instead of the whole 4K film": "Telefoonformaat: zo'n 5 GB in 1080p in plaats van de hele 4K-film",
    "This PC makes the smaller copy now, and the phone copies it from here the next time the AirGrabber app is open at home.":
        "Deze pc maakt de kleinere kopie nu, en de telefoon kopieert die van hier zodra de AirGrabber-app weer thuis openstaat.",
    "Making it phone-sized {percent}%": "Telefoonformaat maken {percent}%",
    "Phone-sized, ready": "Telefoonformaat, klaar",
    "Phone-sized": "Telefoonformaat",
    "Phone-sized copy failed": "Telefoonformaat mislukt",
    "Phone features on": "Telefoonfuncties aan",
    "Phone features off": "Telefoonfuncties uit",
    "This counts from the next time AirGrabber starts. Your paired phones are kept.":
        "Dit geldt vanaf de volgende keer dat AirGrabber start. Je gekoppelde telefoons blijven bewaard.",
    "AirGrabber couldn't switch the phone features.": "AirGrabber kon de telefoonfuncties niet omzetten.",
    "Get the phone app": "De telefoonapp downloaden",
    "Later": "Later",
    "Get the phone app…": "Telefoonapp downloaden…",
    "Point your phone's camera at this code to download the AirGrabber app, then open the file to install it. Your phone may warn that the app isn't from the Play Store: that's expected.":
        "Richt de camera van je telefoon op deze code om de AirGrabber-app te downloaden, en open het bestand om hem te installeren. Je telefoon waarschuwt misschien dat de app niet uit de Play Store komt: dat hoort zo.",
    "Open this link on your phone to download the AirGrabber app:": "Open deze link op je telefoon om de AirGrabber-app te downloaden:",
    "Reading the episodes from Plex…": "De afleveringen uit Plex lezen…",
    "Plex didn't answer, so try again in a moment.": "Plex antwoordde niet, dus probeer het zo nog eens.",
    "Reports from friends don't arrive on this PC.": "Rapporten van vrienden komen niet op deze pc binnen.",
    "That film isn't in Plex any more, so refresh the Library.":
        "Die film staat niet meer in Plex, dus vernieuw de Bibliotheek.",
    "Plex couldn't find that film to match it to, so try another one.":
        "Plex kon die film niet vinden om hem aan te koppelen, dus probeer een andere.",
    "TMDB doesn't know that film, so search again.": "TMDB kent die film niet, dus zoek opnieuw.",
    "TMDB didn't answer, so try again in a moment.": "TMDB antwoordde niet, dus probeer het zo nog eens.",
    "That isn't in Continue watching any more, so refresh the Library.":
        "Dat staat niet meer bij Verder kijken, dus vernieuw de Bibliotheek.",
    "Plex has no episodes of this show.": "Plex heeft geen afleveringen van deze serie.",
    "Reading the episodes from your folders…": "De afleveringen uit je mappen lezen…",
    "Your folders have no episodes of this show.": "Je mappen hebben geen afleveringen van deze serie.",
    "Specials": "Specials",
    "on the phone": "op de telefoon",
    "{n} episode chosen": "{n} aflevering gekozen",
    "{n} episodes chosen": "{n} afleveringen gekozen",
    "Send": "Versturen",
    "Sent {title} to {phone}.": "{title} naar {phone} gestuurd.",
    "Sent {n} episode to {phone}.": "{n} aflevering naar {phone} gestuurd.",
    "Sent {n} episodes to {phone}.": "{n} afleveringen naar {phone} gestuurd.",
    "⬆ Upgrade": "⬆ Verbeteren",
    "Find a better copy: 1080p or 4K": "Zoek een betere versie: 1080p of 4K",
    # The Library page's follow mark and round ↻ (mockups/library-calmer.html).
    "Follow": "Volgen",
    "Following": "Gevolgd",
    "Check now": "Nu controleren",
    "Scan this with the AirGrabber app": "Scan dit met de AirGrabber-app",
    "That code has expired, so click Connect a phone for a new one.":
        "Die code is verlopen, dus klik op Telefoon verbinden voor een nieuwe.",
    "Connected phones": "Verbonden telefoons",
    "No phones are connected yet.": "Er zijn nog geen telefoons verbonden.",
    "The AirGrabber app on your phone reaches AirGrabber over your home network, never from outside it.":
        "De AirGrabber-app op je telefoon bereikt AirGrabber via je thuisnetwerk, nooit van buitenaf.",
    "The person this phone follows was removed from AirGrabber, so connect the phone again from AirGrabber's Settings.":
        "De persoon die deze telefoon volgt is uit AirGrabber verwijderd, dus verbind de telefoon opnieuw via de Instellingen van AirGrabber.",
    "The shortlist is full, so clear it first.":
        "De shortlist is vol, dus maak hem eerst leeg.",
    "AirGrabber can't find {title} to download, so choose something else.":
        "AirGrabber kan {title} niet vinden om te downloaden, dus kies iets anders.",
    "AirGrabber couldn't look up {title} just now, so try again in a moment.":
        "AirGrabber kon {title} nu niet opzoeken, dus probeer het zo nog eens.",
    # app/services/phone/collection.py
    "AirGrabber couldn't look up the films in this series just now, so try again in a moment.":
        "AirGrabber kon de films uit deze reeks nu niet opzoeken, dus probeer het zo nog eens.",
    "That isn't on your list any more, so refresh the list.":
        "Dat staat niet meer op je lijst, dus ververs de lijst.",
    "{label} isn't out yet, so try again once it is.":
        "{label} is nog niet uit, dus probeer het opnieuw zodra het uit is.",
    "No downloads found for {label}, so try again later.":
        "Geen downloads gevonden voor {label}, dus probeer het later opnieuw.",
    "That download isn't available any more, so look for downloads again.":
        "Die download is niet meer beschikbaar, dus zoek opnieuw naar downloads.",
    # app/services/phone/settings.py
    "AirGrabber doesn't offer that quality, so choose another one.":
        "AirGrabber biedt die kwaliteit niet aan, dus kies een andere.",
    "Choose at least one subtitle language that AirGrabber offers.":
        "Kies minstens één ondertiteltaal die AirGrabber aanbiedt.",
    "AirGrabber couldn't read that pause time, so try again or update the AirGrabber app.":
        "AirGrabber kon die pauzetijd niet lezen, dus probeer het opnieuw of werk de AirGrabber-app bij.",
    "That person isn't in AirGrabber any more, so choose someone else.":
        "Die persoon staat niet meer in AirGrabber, dus kies iemand anders.",
    "AirGrabber couldn't use that setting, so try another one.":
        "AirGrabber kon die instelling niet gebruiken, dus probeer een andere.",
    # app/services/phone/find.py
    "That search isn't there any more, so search again.":
        "Die zoekopdracht is er niet meer, dus zoek opnieuw.",
    "Searching needs a TMDB key: add one in AirGrabber's Settings.":
        "Zoeken kan alleen met een TMDB-sleutel: voeg er een toe in de Instellingen van AirGrabber.",
    "TMDB refused the key in AirGrabber's Settings, so check it there.":
        "TMDB weigerde de sleutel in de Instellingen van AirGrabber, dus controleer hem daar.",
    "AirGrabber can't find {title} to follow, so choose something else.":
        "AirGrabber kan {title} niet vinden om te volgen, dus kies iets anders.",
    "Nothing was found by that name, so try other words.":
        "Er is niets gevonden met die naam, dus probeer andere woorden.",
    "AirGrabber couldn't search just now, so try again in a moment.":
        "AirGrabber kon nu niet zoeken, dus probeer het zo nog eens.",
    # app/services/phone/settings.py (the size limits)
    "A size is a number of GB above 0, and the smallest can't be more than the largest.":
        "Een grootte is een aantal GB boven 0, en de kleinste mag niet groter zijn dan de grootste.",
    # app/services/phone/downloads.py (Library's Upgrade)
    "That film isn't below 1080p in your library any more, so refresh the Library.":
        "Die film staat niet meer onder 1080p in je bibliotheek, dus ververs de Bibliotheek.",
    # app/services/phone/pc_settings.py
    "Tick at least one preset for the menu.": "Vink minstens één voorinstelling aan voor het menu.",
    "The right-click menu couldn't be changed, so try again.":
        "Het rechtsklikmenu kon niet worden aangepast, dus probeer het nog eens.",
    "Only AirGrabber on a Windows PC has this setting.":
        "Alleen AirGrabber op een Windows-pc heeft deze instelling.",
    # app/services/phone/discover.py
    "AirGrabber couldn't reach TMDB just now, so try again in a moment.":
        "AirGrabber kon TMDB nu niet bereiken, dus probeer het zo nog eens.",
    "AirGrabber couldn't reach TVMaze just now, so try again in a moment.":
        "AirGrabber kon TVMaze nu niet bereiken, dus probeer het zo nog eens.",
    "You already follow {title}.": "Je volgt {title} al.",
    "You follow {title} now.": "Je volgt {title} nu.",
    # app/services/phone/shows.py
    "You don't follow that show, so follow it first.":
        "Je volgt die serie niet, dus volg hem eerst.",
    "There's nothing to undo for that show any more.":
        "Er valt voor die serie niets meer ongedaan te maken.",
    "That show isn't in your library any more, so refresh the Library.":
        "Die serie staat niet meer in je bibliotheek, dus vernieuw de Bibliotheek.",
    "AirGrabber can't use qBittorrent instead here, so change the torrent program in Settings.":
        "AirGrabber kan hier geen qBittorrent gebruiken, dus kies het torrentprogramma in Instellingen.",
    "Only AirGrabber's player on this PC can ask for that.":
        "Alleen de speler van AirGrabber op deze pc kan daarom vragen.",
    "Subtitles for a file from Explorer can only be found on Windows.":
        "Ondertitels voor een bestand uit Verkenner kunnen alleen op Windows worden gezocht.",
    "That's a lot of subtitle searches at once, so wait a minute.":
        "Dat zijn veel ondertitelzoekacties tegelijk, dus wacht even.",
    "MediaForge isn't running, so subtitles can't be found right now.":
        "MediaForge draait niet, dus er kunnen nu geen ondertitels worden gezocht.",
    "Windows couldn't open that folder, so try again.":
        "Windows kon die map niet openen, dus probeer het opnieuw.",
    "AirGrabber can't use that choice, so pick another.":
        "AirGrabber kan die keuze niet gebruiken, dus kies een andere.",
    "AirGrabber couldn't find {name} on TMDB.": "AirGrabber kon {name} niet vinden op TMDB.",
    "AirGrabber couldn't find that title on TMDB.":
        "AirGrabber kon die titel niet vinden op TMDB.",
    "The Forge is still starting, so try again in a moment.":
        "De Forge start nog op, dus probeer het zo opnieuw.",
    "Already sorted, or AirGrabber restarted.":
        "Al geregeld, of AirGrabber is opnieuw gestart.",
    "Moved the old copy to the Duplicates folder and put this one in its place. Undo on the PC "
    "puts both back.":
        "Het oude exemplaar staat nu in de map Duplicates en deze staat op zijn plek. Ongedaan "
        "maken op de pc zet ze allebei terug.",
    "Moved the old copy to the folder chosen on the PC and put this one in its place. Undo on "
    "the PC puts both back.":
        "Het oude exemplaar staat nu in de map die op de pc is gekozen en deze staat op zijn "
        "plek. Ongedaan maken op de pc zet ze allebei terug.",
    "Put this one in the library; there was no old copy to move.":
        "Deze staat nu in de bibliotheek; er was geen oud exemplaar om te verplaatsen.",
    "Couldn't put this one in its place, so sort it out on the PC.":
        "Deze op zijn plek zetten lukte niet, dus los het op op de pc.",
    "Your library folder is the top of a drive or share, so choose on the PC where replaced "
    "copies go first.":
        "Je bibliotheekmap is de bovenste map van een schijf of share, dus kies eerst op de pc "
        "waar vervangen exemplaren heen gaan.",
    "Moved this download to the Duplicates folder. The one in your library stays. Undo on the PC "
    "puts it back.":
        "Deze download is naar de map Duplicates verplaatst. Die in je bibliotheek blijft. "
        "Ongedaan maken op de pc zet hem terug.",
    "Moved this download to the folder chosen on the PC. The one in your library stays. Undo on "
    "the PC puts it back.":
        "Deze download is naar de map verplaatst die op de pc is gekozen. Die in je bibliotheek "
        "blijft. Ongedaan maken op de pc zet hem terug.",
    "Left this download alone, because it couldn't go to the Duplicates folder. The one in your "
    "library stays.":
        "Deze download wordt met rust gelaten, omdat hij niet naar de map Duplicates kon. Die in "
        "je bibliotheek blijft.",
    "Left this download alone: your library folder is the top of a drive or share, so choose on "
    "the PC where Duplicates go first. The one in your library stays.":
        "Deze download wordt met rust gelaten: je bibliotheekmap is de bovenkant van een schijf "
        "of share, dus kies eerst op de pc waar Duplicates naartoe gaan. Die in je bibliotheek "
        "blijft.",
    "Couldn't move this download to the Duplicates folder, so it stays where it is. Sort it out "
    "on the PC.":
        "Deze download naar de map Duplicates verplaatsen lukte niet, dus hij blijft waar hij is. "
        "Los het op op de pc.",
    "Couldn't leave this download alone, so sort it out on the PC.":
        "Deze download met rust laten lukte niet, dus los het op op de pc.",
    "TMDB can't be reached just now, so try again in a moment.":
        "TMDB is nu niet bereikbaar, dus probeer het zo opnieuw.",
    "TMDB doesn't know that title, so search for it again.":
        "TMDB kent die titel niet, dus zoek hem opnieuw.",
    "Sort this out on the PC.": "Los dit op op de pc.",
    "Couldn't move it.": "Verplaatsen lukte niet.",
    "{reason} Sort this out on the PC.": "{reason} Los dit op op de pc.",
    "Moved {n} file into the library.": "{n} bestand naar de bibliotheek verplaatst.",
    "Moved {n} files into the library.": "{n} bestanden naar de bibliotheek verplaatst.",
    "Moved {moved} of {total} files. {reason} Sort out the rest on the PC.":
        "{moved} van {total} bestanden verplaatst. {reason} Los de rest op op de pc.",
    "Nothing needed moving.": "Er hoefde niets verplaatst te worden.",
    # app/services/playback.py, app/ui/play_control.py (▶ Play in the info windows)
    "▶ Finding {name}…": "▶ {name} zoeken…",
    "▶ Playing {name} in VLC.": "▶ {name} speelt af in VLC.",
    "▶ Playing {name} in your video player.": "▶ {name} speelt af in je videospeler.",
    "Plex didn't answer, so try ▶ Play again in a moment.":
        "Plex antwoordde niet, dus probeer ▶ Afspelen zo nog eens.",
    "Plex doesn't say which file {name} is.": "Plex zegt niet welk bestand {name} is.",
    "MediaForge is off, so AirGrabber doesn't know your Series and Movies folders.":
        "MediaForge staat uit, dus AirGrabber weet niet waar je mappen Series en Films zijn.",
    "AirGrabber can't find {name} in your folders right now.":
        "AirGrabber kan {name} nu niet vinden in je mappen.",
    "AirGrabber couldn't start a video player for {name}.":
        "AirGrabber kon geen videospeler starten voor {name}.",
    "The folder didn't answer in time. Try again.":
        "De map antwoordde niet op tijd. Probeer het opnieuw.",
    "▶ Play": "▶ Afspelen",
    "Play it on this PC": "Afspelen op deze pc",
    "Play {code} on this PC": "{code} afspelen op deze pc",
    "Choose an episode to play.": "Kies een aflevering om af te spelen.",
    "Downloaded": "Gedownload",
    # app/media_player.py (AirGrabber's own video player: the app passes these on its command line)
    "Play (Space)": "Afspelen (spatie)",
    "Pause (Space)": "Pauzeren (spatie)",
    "Back 10 seconds (←)": "10 seconden terug (←)",
    "Forward 30 seconds (→)": "30 seconden vooruit (→)",
    "Mute (M)": "Geluid uit (M)",
    "Sound on (M)": "Geluid aan (M)",
    "Full screen (F)": "Volledig scherm (F)",
    "Leave full screen (Esc)": "Volledig scherm verlaten (Esc)",
    "Stay on top": "Altijd bovenaan",
    "Mini player (Ctrl+H)": "Minispeler (Ctrl+H)",
    "Back to the window (Ctrl+H)": "Terug naar het venster (Ctrl+H)",
    "Close (Ctrl+W)": "Sluiten (Ctrl+W)",
    "Previous episode (P)": "Vorige aflevering (P)",
    "Next episode (N)": "Volgende aflevering (N)",
    "Subtitles {delay} ms": "Ondertitels {delay} ms",
    "Audio {delay} ms": "Audio {delay} ms",
    "Speed {speed}×": "Snelheid {speed}×",
    "Sync… ({keys})": "Synchroniseren… ({keys})",
    "{ms} ms earlier ({key})": "{ms} ms eerder ({key})",
    "{ms} ms later ({key})": "{ms} ms later ({key})",
    "Back to 0 ms": "Terug naar 0 ms",
    "Audio": "Audio",
    "Find subtitles…": "Ondertitels vinden…",
    "Always pick: {language}": "Altijd kiezen: {language}",
    "The video's own": "Zoals in de video",
    "Track {number}": "Spoor {number}",
    "Resume from {time}": "Verder kijken vanaf {time}",
    "Start over": "Opnieuw beginnen",
    "Skip intro": "Intro overslaan",
    "Next episode {label} in {n}…": "Volgende aflevering {label} over {n}…",
    "Play now": "Nu afspelen",
    # app/ui/media_player.py (▶ Play in AirGrabber's own player: the app's side)
    "▶ Playing {name}.": "▶ {name} speelt af.",
    "Plex didn't answer, so your place isn't saved there right now.":
        "Plex antwoordde niet, dus waar je bent wordt daar nu niet bewaard.",
    "{player} needs VLC installed (64-bit), so this opens in VLC.":
        "{player} heeft VLC (64-bit) nodig, dus dit opent in VLC.",
    "{player} needs VLC installed (64-bit), so this opens in your video player.":
        "{player} heeft VLC (64-bit) nodig, dus dit opent in je videospeler.",
    "{player} couldn't be started, so this opens in VLC.":
        "{player} kon niet starten, dus dit opent in VLC.",
    "{player} couldn't be started, so this opens in your video player.":
        "{player} kon niet starten, dus dit opent in je videospeler.",
    "{player} couldn't be started.":
        "{player} kon niet starten.",
    "That's a lot of subtitle searches at once. Try again in a minute.":
        "Dat zijn veel zoekacties naar ondertitels tegelijk. Probeer het over een minuut nog eens.",
    "{player} needs VLC installed (64-bit).":
        "{player} heeft VLC (64-bit) nodig.",
    "Opened in VLC.": "Geopend in VLC.",
    "{label} · foreign speech only": "{label} · alleen anderstalige stukken",
    "{language} (find others)": "{language} (andere zoeken)",
    "Foreign speech only": "Alleen anderstalige stukken",
    "There are no other subtitles in that language.": "Er zijn geen andere ondertitels in die taal.",
    "VLC isn't installed, so this plays in {player}.":
        "VLC is niet geïnstalleerd, dus dit speelt af in {player}.",
    "This video isn't on this PC, so it plays in {player}.":
        "Deze video staat niet op deze pc, dus hij speelt af in {player}.",
    "{player} needs VLC installed (64-bit), and this video isn't on this PC to open another way.":
        "{player} heeft VLC (64-bit) nodig, en deze video staat niet op deze pc om op een andere manier te openen.",
    "The folder with this video didn't answer in time. Try again in a moment.":
        "De map met deze video antwoordde niet op tijd. Probeer het zo nog eens.",
    "AirGrabber has no library to play from: connect Plex or count your own folders.":
        "AirGrabber heeft geen bibliotheek om uit af te spelen: koppel Plex of tel je eigen mappen.",
    "AirGrabber doesn't know this PC any more. Connect it again in the AirGrabber app.":
        "AirGrabber kent deze pc niet meer. Verbind hem opnieuw in de AirGrabber-app.",
    "This isn't the AirGrabber you connected to, so nothing was sent to it.":
        "Dit is niet de AirGrabber waarmee je verbonden bent, dus er is niets naartoe gestuurd.",
    "AirGrabber didn't answer. Is it running?":
        "AirGrabber antwoordde niet. Draait het?",
    "AirGrabber's answer couldn't be read. Update AirGrabber and the player together.":
        "Het antwoord van AirGrabber kon niet worden gelezen. Werk AirGrabber en de speler samen bij.",
    "This player can't do that yet.":
        "Deze speler kan dat nog niet.",
    "Plex didn't answer, so this can't play right now. Try again in a moment.":
        "Plex antwoordde niet, dus dit kan nu niet spelen. Probeer het zo nog eens.",
    "AirGrabber's app isn't installed, so the file wasn't added to MediaForge.":
        "De app van AirGrabber is niet geïnstalleerd, dus het bestand is niet aan MediaForge toegevoegd.",
    "AirGrabber didn't open, so the file wasn't added to MediaForge.":
        "AirGrabber ging niet open, dus het bestand is niet aan MediaForge toegevoegd.",
    "AirGrabber didn't take the file for MediaForge.":
        "AirGrabber nam het bestand niet aan voor MediaForge.",
    "MediaForge is off, so subtitles can't be found.":
        "MediaForge staat uit, dus er kunnen geen ondertitels worden gevonden.",
    "OpenSubtitles has no subtitles in that language for this video.":
        "OpenSubtitles heeft geen ondertitels in die taal voor deze video.",
    "The video isn't there any more, so no subtitles were saved.":
        "De video staat er niet meer, dus er zijn geen ondertitels bewaard.",
    "Finding subtitles isn't available in this version.":
        "Ondertitels vinden kan nog niet in deze versie.",
    "The subtitles couldn't be fetched.": "De ondertitels konden niet worden opgehaald.",
    # app/ui/folders_page.py, app/ui/folder_library_settings.py and Plex & library's line
    # (Settings → Folders, set once; your own folders)
    "Sort into this one": "Hierin sorteren",
    "sorted series go here": "gesorteerde series komen hier",
    "sorted films go here": "gesorteerde films komen hier",
    "No Series folder yet: sorted series stay where they were downloaded.":
        "Nog geen seriemap: gesorteerde series blijven staan waar ze gedownload zijn.",
    "No Movies folder yet: sorted films stay where they were downloaded.":
        "Nog geen filmmap: gesorteerde films blijven staan waar ze gedownload zijn.",
    "Where sorted files go shows once MediaForge is ready.":
        "Waar gesorteerde bestanden heen gaan, zie je zodra MediaForge klaar is.",
    "Count what's in them": "Tellen wat erin staat",
    "Count these folders as “had”": "Deze mappen tellen als “heb je al”",
    "Count these folders as “had”, beside Plex": "Deze mappen tellen als “heb je al”, naast Plex",
    "{films} · {series} from your own folders count beside Plex.":
        "{films} · {series} uit je eigen mappen tellen mee naast Plex.",
    "{films} · {series} from your own folders count as your library.":
        "{films} · {series} uit je eigen mappen tellen als je bibliotheek.",
    "Set under Folders →": "Instellen bij Mappen →",
    "Your own folders": "Je eigen mappen",
    "No Plex? AirGrabber can read the folders that hold your films and series instead.":
        "Geen Plex? AirGrabber kan dan de mappen lezen waar je films en series in staan.",
    "+ Add a folder": "+ Map toevoegen",
    "Leave this folder out": "Deze map weglaten",
    "Reading your folders…": "Je mappen worden gelezen…",
    "None of these folders could be reached, so the change wasn't saved: the folders below are the ones still in use.":
        "Geen van deze mappen was bereikbaar, dus de wijziging is niet bewaard: hieronder staan de mappen die nog worden gebruikt.",
    "None of these folders could be reached, so nothing was switched on. Check that they're there, then try again.":
        "Geen van deze mappen was bereikbaar, dus er is niets aangezet. Kijk of ze er zijn en probeer het dan opnieuw.",
    "Checking your folders…": "Je mappen worden gecontroleerd…",
    "A second shelf beside Plex: what's in these folders shows under Downloaded and counts as had.":
        "Een tweede plank naast Plex: wat in deze mappen staat, komt onder Gedownload en telt als iets wat je al hebt.",
    "{films} · {series} · {episodes} · checked {when}":
        "{films} · {series} · {episodes} · gecontroleerd {when}",
    "{n} series": "{n} series",
    "{n} file couldn't be recognised: it's listed on the Library page.":
        "{n} bestand kon niet worden herkend: het staat op de bibliotheekpagina.",
    "{n} files couldn't be recognised: they're listed on the Library page.":
        "{n} bestanden konden niet worden herkend: ze staan op de bibliotheekpagina.",
    "Can't reach {folder}: what was found there last time still counts.":
        "Kan {folder} niet bereiken: wat er de vorige keer gevonden is, telt nog mee.",
    "Reading {folder} takes a while: what was found there last time still counts until it's done.":
        "{folder} lezen duurt even: wat er de vorige keer gevonden is, telt mee tot het klaar is.",
    "These folders answered, but reading them takes longer than usual, so nothing was switched on yet. AirGrabber goes on reading: try again in a minute.":
        "Deze mappen antwoordden, maar ze lezen duurt langer dan normaal, dus er is nog niets aangezet. AirGrabber leest verder: probeer het over een minuutje opnieuw.",
    "These folders answered, but reading them takes longer than usual, so the change wasn't saved yet. AirGrabber goes on reading: try again in a minute.":
        "Deze mappen antwoordden, maar ze lezen duurt langer dan normaal, dus de wijziging is nog niet bewaard. AirGrabber leest verder: probeer het over een minuutje opnieuw.",
    # app/ui/views/library_view.py and app/services/plex_library.py with your own folders
    "Nothing from your folders yet": "Nog niets uit je mappen",
    "Couldn't recognise ({n})": "Niet herkend ({n})",
    "These files' names don't say which film or episode they are.":
        "Uit de namen van deze bestanden blijkt niet welke film of aflevering het is.",
    "Tidy up in MediaForge": "Opruimen in MediaForge",
    "Adds these files to MediaForge's queue, where you can name and sort them":
        "Zet deze bestanden in de wachtrij van MediaForge, waar je ze een naam geeft en ordent",
    "…and {n} more file": "…en nog {n} bestand",
    "…and {n} more files": "…en nog {n} bestanden",
    "From your folders": "Uit je mappen",
    "From your folders · checked {time}": "Uit je mappen · gecontroleerd om {time}",
    # Settings, reorganized (2026-11-19): its pages and the texts pointing at them
    "Watching": "Kijken",
    "Naming": "Naamgeving",
    "Found on OpenSubtitles.com and saved next to your videos.":
        "Gevonden op OpenSubtitles.com en opgeslagen naast je video's.",
    'No torrent program is set up on this PC. Install one, such as qBittorrent, or choose another option under "Torrent program" in Settings.':
        'Er is geen torrentprogramma ingesteld op deze pc. Installeer er een, zoals qBittorrent, of kies een andere optie onder "Torrentprogramma" in Instellingen.',
    "Connect Plex in Settings → Plex & library or choose your own folders in Settings → Folders first to use the phone app.":
        "Koppel eerst Plex in Instellingen → Plex en bibliotheek of kies je eigen mappen in Instellingen → Mappen om de telefoon-app te gebruiken.",
    "AirGrabber has no library yet, so connect Plex or choose your folders in AirGrabber's Settings → Plex & library or Settings → Folders.":
        "AirGrabber heeft nog geen bibliotheek, dus koppel Plex of kies je mappen in AirGrabber bij Instellingen → Plex en bibliotheek of Instellingen → Mappen.",
    "Connect Plex in Settings → Plex & library first.":
        "Koppel eerst Plex via Instellingen → Plex en bibliotheek.",
    "Choose your Series folder in Settings › Folders, so ▶ Play can find {name}.":
        "Kies je map Series in Instellingen › Mappen, zodat ▶ Afspelen {name} kan vinden.",
    "Choose your Movies folder in Settings › Folders, so ▶ Play can find {name}.":
        "Kies je map Films in Instellingen › Mappen, zodat ▶ Afspelen {name} kan vinden.",
    "{name} isn't in your Series folder from this PC: check the Series folder in Settings › Folders.":
        "{name} staat vanaf deze pc niet in je map Series: controleer de map Series in Instellingen › Mappen.",
    "{name} isn't in your Movies folder from this PC: check the Movies folder in Settings › Folders.":
        "{name} staat vanaf deze pc niet in je map Films: controleer de map Films in Instellingen › Mappen.",
    "Your followed shows, film watchlist, download history and settings go into one file. Load it on another PC in Settings → Updates & backup.":
        "Je gevolgde series, je kijklijst, je downloadgeschiedenis en je instellingen komen in één bestand. Laad het op een andere pc via Instellingen → Updates en back-up.",
    "The torrent program stays as it was on this PC: the backup's qBittorrent was on the other PC.":
        "Het torrentprogramma blijft zoals het op deze pc was: de qBittorrent uit de back-up stond op de andere pc.",
    "Explorer": "Verkenner",
    "Plex & library →": "Plex en bibliotheek →",
    "For new shows and films": "Voor nieuwe series en films",
    "You can still change this for each show and each film.":
        "Je kunt dit nog per serie en per film aanpassen.",
    "TMDB": "TMDB",
    "Sites": "Sites",
    "Overview": "Overzicht",
    "Torrent program": "Torrentprogramma",
    "Quality & sources": "Kwaliteit en bronnen",
    "Folders": "Mappen",
    "Sorting": "Sorteren",
    "Plex & library": "Plex en bibliotheek",
    "Playing": "Afspelen",
    "Accounts & keys": "Accounts en sleutels",
    "Pages": "Pagina's",
    "Windows": "Windows",
    "Updates & backup": "Updates en back-up",
    "Your files": "Je bestanden",
    "How AirGrabber is set up. Click a card to change it.":
        "Hoe AirGrabber is ingesteld. Klik op een kaart om iets te veranderen.",
    "Which releases AirGrabber looks for, where, and which it skips.":
        "Welke releases AirGrabber zoekt, waar, en welke het overslaat.",
    "What AirGrabber downloads on its own.": "Wat AirGrabber zelf downloadt.",
    "Set once: AirGrabber counts what's in them, and sorted files go into them.":
        "Eén keer instellen: AirGrabber telt wat erin staat, en gesorteerde bestanden gaan erin.",
    "Finished downloads renamed and moved into your folders by themselves.":
        "Voltooide downloads, vanzelf hernoemd en naar je mappen verplaatst.",
    "How files and folders are named, and what comes along.":
        "Hoe bestanden en mappen heten, en wat er meekomt.",
    "What you already have isn't shown as missing and isn't downloaded again.":
        "Wat je al hebt, staat niet als ontbrekend en wordt niet opnieuw gedownload.",
    "What plays when you click ▶ Play.": "Welke speler opent als je op ▶ Afspelen klikt.",
    "The services AirGrabber talks to. Keys and passwords stay on this PC.":
        "De diensten waar AirGrabber mee praat. Sleutels en wachtwoorden blijven op deze pc.",
    "How AirGrabber looks.": "Hoe AirGrabber eruitziet.",
    "Language and how the pages are laid out.": "De taal, en hoe de pagina's zijn ingedeeld.",
    "How AirGrabber fits into Windows.": "Hoe AirGrabber in Windows past.",
    "New versions, going back, and keeping your things safe.":
        "Nieuwe versies, teruggaan, en je spullen veilig bewaren.",
    "Progress shows when AirGrabber can reach your torrent program — set it up in Settings → Torrent program":
        "De voortgang verschijnt als AirGrabber je torrentprogramma kan bereiken — stel het in bij Instellingen → Torrentprogramma",
    "AirGrabber never shows or picks releases from {group} again. You can undo this in Settings → Quality & sources.":
        "AirGrabber toont of kiest nooit meer releases van {group}. Je kunt dit terugdraaien in Instellingen → Kwaliteit en bronnen.",
    "Choose where finished downloads end up first (Settings → Folders)":
        "Kies eerst waar voltooide downloads terechtkomen (Instellingen → Mappen)",
    "AirGrabber reads Plex every half hour; Settings → Plex & library → Check now reads it at once.":
        "AirGrabber leest Plex elk half uur; Instellingen → Plex en bibliotheek → Nu controleren leest het meteen.",
    "AirGrabber reads your folders every 6 hours; Settings → Folders → Check now reads them at once.":
        "AirGrabber leest je mappen elke 6 uur; Instellingen → Mappen → Nu controleren leest ze meteen.",
    # Settings in the app: the Plex page (app/services/phone/plex_setup.py).
    "Plex doesn't list that server any more, so choose another one.":
        "Plex noemt die server niet meer, dus kies een andere.",
    "That library isn't on the Plex server any more, so check again.":
        "Die bibliotheek staat niet meer op de Plex-server, dus controleer opnieuw.",
    "AirGrabber isn't signed in to Plex, so sign in first.":
        "AirGrabber is niet aangemeld bij Plex, dus meld je eerst aan.",
    # Settings in the app: the search sites (app/services/phone/search_sites.py).
    "That isn't a full address like http://192.168.1.10:9696, so check it.":
        "Dat is geen volledig adres zoals http://192.168.1.10:9696, dus controleer het.",
    "AirGrabber couldn't use that list, so check it and try again.":
        "AirGrabber kon die lijst niet gebruiken, dus controleer hem en probeer het opnieuw.",
    # Settings in the app: the folders (app/services/phone/folder_setup.py).
    "AirGrabber can't find that folder, so choose another one.":
        "AirGrabber kan die map niet vinden, dus kies een andere.",
    "AirGrabber counts what's in these folders, so it keeps one: switch counting off first.":
        "AirGrabber telt wat er in deze mappen staat en houdt er dus één: zet het tellen eerst uit.",
    "Add a Series or Movies folder first, then switch counting on.":
        "Voeg eerst een map voor series of films toe en zet dan het tellen aan.",
    # Settings in the app: the download program (app/services/phone/download_program.py).
    "That isn't a full address like http://192.168.1.10:8080, so check it.":
        "Dat is geen volledig adres zoals http://192.168.1.10:8080, dus controleer het.",
    "This AirGrabber can't download that way, so choose another one.":
        "Deze AirGrabber kan niet op die manier downloaden, dus kies een andere.",
    "AirGrabber set this qBittorrent up itself and looks after its settings. To use another one, "
    "choose another program or address.":
        "AirGrabber heeft deze qBittorrent zelf ingesteld en beheert de instellingen ervan. Wil "
        "je een andere gebruiken, kies dan een ander programma of adres.",
    # Stage 4: playing through the server (app/services/phone/play.py).
    "AirGrabber can't find that video any more, so choose another one.":
        "AirGrabber kan die video niet meer vinden, dus kies een andere.",
    # The Downloads page in the app (app/services/phone/downloads_page.py).
    "Only the AirGrabber app on this PC can stop or restart its server.":
        "Alleen de AirGrabber-app op deze pc kan de server stoppen of herstarten.",
    "AirGrabber on this PC is still moving or sorting files. Try again in a minute.":
        "AirGrabber op deze pc is nog bestanden aan het verplaatsen of sorteren. Probeer het over een minuut opnieuw.",
    "Which versions do you get?": "Welke versies krijg je?",
    "Tried by others first.": "Eerst door anderen uitgeprobeerd.",
    "New things first, sometimes with rough edges.": "Nieuwe dingen als eerste, soms met oneffenheden.",
    "You keep version {version} until a newer release comes out.":
        "Je houdt versie {version} totdat er een nieuwere release uitkomt.",
    "This AirGrabber can't change which versions it gets.": "Deze AirGrabber kan niet kiezen welke versies hij krijgt.",
    "AirGrabber couldn't store that choice, so nothing was changed.":
        "AirGrabber kon die keuze niet opslaan, dus er is niets veranderd.",
    "Only the AirGrabber app on this PC can change which versions it gets.":
        "Alleen de AirGrabber-app op deze pc kan veranderen welke versies hij krijgt.",
    "This AirGrabber can't be stopped or restarted from the app.":
        "Deze AirGrabber kan niet vanuit de app worden gestopt of herstart.",
    "Only the AirGrabber app on this PC can go back to the old window.":
        "Alleen de AirGrabber-app op deze pc kan terug naar het oude venster.",
    "This AirGrabber can't go back to the old window.":
        "Deze AirGrabber kan niet terug naar het oude venster.",
    "The choice couldn't be saved, so nothing changed.":
        "De keuze kon niet worden bewaard, dus er is niets veranderd.",
    "This AirGrabber can't update itself, so update it another way (a new image, or the PC).":
        "Deze AirGrabber kan zichzelf niet bijwerken, dus werk hem op een andere manier bij (een nieuwe image, of de pc).",
    "There's no newer AirGrabber to install.":
        "Er is geen nieuwere AirGrabber om te installeren.",
    "There's no earlier version to go back to.":
        "Er is geen eerdere versie om naar terug te gaan.",
    "AirGrabber couldn't note that it should go back, so try again.":
        "AirGrabber kon niet noteren dat hij terug moet, dus probeer het opnieuw.",
    "The key works.": "De sleutel werkt.",
    "TMDB doesn't accept that key, so check it.":
        "TMDB accepteert die sleutel niet, dus controleer hem.",
    "Fill it in first, then check it.": "Vul het eerst in en controleer het dan.",
    "Signed in to OpenSubtitles.": "Aangemeld bij OpenSubtitles.",
    "OpenSubtitles can't be reached just now, so try again in a moment.":
        "OpenSubtitles is nu niet bereikbaar, dus probeer het zo nog eens.",
    "That phone isn't connected to AirGrabber any more.":
        "Die telefoon is niet meer met AirGrabber verbonden.",
    "AirGrabber doesn't have that title any more, so look again.":
        "AirGrabber heeft die titel niet meer, dus kijk opnieuw.",
    "Only a 4K film can go phone-sized, on a PC that makes those copies.":
        "Alleen een 4K-film kan telefoonformaat krijgen, op een pc die zulke kopieën maakt.",
    "AirGrabber is still busy with the last import, so wait for it to finish.":
        "AirGrabber is nog bezig met de vorige import, dus wacht tot die klaar is.",
    "Connect Plex or count your own folders first, so AirGrabber knows what you have.":
        "Koppel eerst Plex of laat je eigen mappen tellen, zodat AirGrabber weet wat je hebt.",
    "Use the Sonarr address on your home network, such as http://192.168.1.10:8989.":
        "Gebruik het Sonarr-adres op je thuisnetwerk, zoals http://192.168.1.10:8989.",
    "AirGrabber couldn't make the report file just now, so try again.":
        "AirGrabber kon het rapportbestand nu niet maken, dus probeer het opnieuw.",
    "That download isn't on the list any more, so look again.":
        "Die download staat niet meer in de lijst, dus kijk opnieuw.",
    "AirGrabber can't tell that download's release group.":
        "AirGrabber kan de releasegroep van die download niet zien.",
    # MediaForge's pages in the app (app/services/phone/forge_pages.py, folder_setup.py).
    "That run isn't in MediaForge's History any more.":
        "Die ronde staat niet meer in de geschiedenis van MediaForge.",
    "That rule isn't there any more, so open the page again.":
        "Die regel bestaat niet meer, dus open de pagina opnieuw.",
    "Add that folder to the list first, then sort into it.":
        "Voeg die map eerst aan de lijst toe en sorteer er dan in.",
    "AirGrabber couldn't get the connection helper. It tries again by itself.":
        "AirGrabber kon de verbindingshulp niet ophalen. Het probeert het vanzelf opnieuw.",
    "Away from home isn't ready in this version yet.":
        "Buitenshuis gebruiken is in deze versie nog niet klaar.",
    "The connection helper stopped. AirGrabber starts it again by itself.":
        "De verbindingshulp is gestopt. AirGrabber start hem vanzelf opnieuw.",
    "Turn on the phone connection first: away from home works through it.":
        "Zet eerst de telefoonverbinding aan: buitenshuis werkt daarmee.",
    "Windows' Smart App Control blocks AirGrabber's connection helper, so away from home is off.":
        "Slimme app-beheer van Windows blokkeert de verbindingshulp van AirGrabber, dus buitenshuis gebruiken staat uit.",
    "Use it away from home":
        "Buitenshuis gebruiken",
    "Reach your library when you are not at home, through your own free Tailscale account. Only a small helper program is added; your phone stays as it is.":
        "Kom aan je bibliotheek als je niet thuis bent, via je eigen gratis Tailscale-account. Er komt alleen een klein hulpprogramma bij; je telefoon blijft zoals hij is.",
    "Get the connection helper (about {size} MB).":
        "Haal de verbindingshulp op (ongeveer {size} MB).",
    "Sign in in your browser. Pick Google, Microsoft or Apple: the same one you will use on your phone.":
        "Log in via je browser. Kies Google, Microsoft of Apple: dezelfde als je op je telefoon gebruikt.",
    "On your phone: open AirGrabber, go to Use it away from home and sign in with the same account.":
        "Op je telefoon: open AirGrabber, ga naar Buitenshuis gebruiken en log in met hetzelfde account.",
    "Turn Wi-Fi off on your phone and open AirGrabber: if your library shows, it works.":
        "Zet wifi uit op je telefoon en open AirGrabber: als je bibliotheek verschijnt, werkt het.",
    "Getting the connection helper… {percent}%":
        "De verbindingshulp wordt opgehaald… {percent}%",
    "Sign in…":
        "Inloggen…",
    "Sign in again…":
        "Opnieuw inloggen…",
    "Your sign-in has expired. Sign in again to keep using it away from home.":
        "Je inlog is verlopen. Log opnieuw in om het buitenshuis te blijven gebruiken.",
    "Sign out":
        "Uitloggen",
    "Signed in as {name}.":
        "Ingelogd als {name}.",
    "Windows' app installer (winget) isn't available here. Install Tailscale from tailscale.com/download instead, then come back.":
        "Het installatieprogramma van Windows (winget) is hier niet beschikbaar. Installeer Tailscale via tailscale.com/download en kom dan terug.",
    "The download didn't work. Check your internet connection and try again.":
        "Het downloaden is niet gelukt. Controleer je internetverbinding en probeer het opnieuw.",
    "You answered No to Windows' question, so nothing was installed.":
        "Je antwoordde Nee op de vraag van Windows, dus er is niets geïnstalleerd.",
    "Windows is busy installing something else. Try again in a minute.":
        "Windows is bezig met een andere installatie. Probeer het over een minuut opnieuw.",
    "There isn't enough free space on this PC to install Tailscale.":
        "Er is niet genoeg vrije ruimte op deze pc om Tailscale te installeren.",
    "This PC's rules don't allow installing Tailscale from here.":
        "De regels van deze pc staan niet toe dat Tailscale hier wordt geïnstalleerd.",
    "Windows needs a restart before Tailscale can be installed.":
        "Windows moet eerst opnieuw opstarten voordat Tailscale kan worden geïnstalleerd.",
    "Tailscale couldn't be installed. Try again, or install it from tailscale.com/download.":
        "Tailscale kon niet worden geïnstalleerd. Probeer het opnieuw, of installeer het via tailscale.com/download.",
    "The firewall rule wasn't made. Windows asks for permission first, so choose Yes.":
        "De firewallregel is niet gemaakt. Windows vraagt eerst toestemming, kies dan Ja.",
    "That didn't work. Try again in a moment.":
        "Dat is niet gelukt. Probeer het zo meteen opnieuw.",
    "As a last resort AirGrabber can use Tailscale's own app instead, which Windows trusts. It is only installed when you click, Windows asks for permission first, and no Windows protection is changed.":
        "Als laatste redmiddel kan AirGrabber de eigen app van Tailscale gebruiken, die Windows wel vertrouwt. Die wordt alleen geïnstalleerd als je klikt, Windows vraagt eerst toestemming en er wordt geen beveiliging van Windows aangepast.",
    "Install Tailscale's app…":
        "Tailscale-app installeren…",
    "Installing Tailscale's app… Windows may ask for permission first.":
        "De Tailscale-app wordt geïnstalleerd… Windows kan eerst om toestemming vragen.",
    "Open the Tailscale app (near the clock) and sign in with the same account as on your phone.":
        "Open de Tailscale-app (bij de klok) en log in met hetzelfde account als op je telefoon.",
    "Away from home works through Tailscale's app.":
        "Buitenshuis gebruiken werkt via de Tailscale-app.",
    "Allow phones through the firewall…":
        "Telefoons door de firewall laten…",
    "Adds one Windows Firewall rule that lets only your Tailscale network reach AirGrabber's phone connection. Windows asks first.":
        "Voegt één regel aan de Windows-firewall toe waardoor alleen jouw Tailscale-netwerk bij de telefoonverbinding van AirGrabber kan. Windows vraagt eerst toestemming.",
    "The firewall rule is in place.":
        "De firewallregel staat klaar.",
    "Windows is asking for permission…":
        "Windows vraagt om toestemming…",
    "The firewall rule is still there. You can remove it in Windows Firewall: it is called “AirGrabber phone connection (Tailscale only)”.":
        "De firewallregel staat er nog. Je kunt hem verwijderen in Windows Firewall: hij heet “AirGrabber phone connection (Tailscale only)”.",
    "Casting to a TV only works at home.":
        "Casten naar een tv werkt alleen thuis.",
    "AirGrabber doesn't know that TV any more, so look at the list of TVs again.":
        "AirGrabber kent die tv niet meer, dus kijk nog eens in de lijst met tv's.",
    "Sending to a TV only works at home.":
        "Naar een tv sturen werkt alleen thuis.",
    "The TV is playing something else, so choose to play this instead, or leave it.":
        "De tv speelt iets anders af, dus kies om dit in plaats daarvan af te spelen, of laat het zo.",
    "Open AirGrabber on the TV first, then try again.":
        "Open eerst AirGrabber op de tv en probeer het dan nog eens.",
    "The TV didn't answer, so check that it is on and on the same network, then try again.":
        "De tv gaf geen antwoord, dus controleer of hij aanstaat en op hetzelfde netwerk zit en probeer het dan nog eens.",
    "That code didn't work, so start again to get a new one from the TV.":
        "Die code werkte niet, dus begin opnieuw om een nieuwe van de tv te krijgen.",
    "This PC can't link to a TV, because a part AirGrabber needs for it isn't installed.":
        "Deze pc kan geen koppeling met een tv maken, omdat een onderdeel dat AirGrabber daarvoor nodig heeft niet is geïnstalleerd.",
    "Installing qBittorrent":
        "qBittorrent installeren",
    "Setting qBittorrent up":
        "qBittorrent instellen",
    "Waiting for you to close qBittorrent":
        "Wachten tot je qBittorrent sluit",
    "Sorting needs a Series or a Films folder first, so choose one in Folders.":
        "Sorteren heeft eerst een Series- of Filmsmap nodig, dus kies er een bij Mappen.",
    "starting": "wordt gestart",
    "Getting Prowlarr ready…": "Prowlarr wordt klaargemaakt…",
    "Prowlarr is starting…": "Prowlarr wordt gestart…",
    "✓ Prowlarr is built in": "✓ Prowlarr zit in AirGrabber",
    "⚠ Prowlarr is built in": "⚠ Prowlarr zit in AirGrabber",
    "⚠ Connected to Prowlarr on this PC": "⚠ Verbonden met Prowlarr op deze pc",
    "{working} of {total} sites working": "{working} van de {total} sites werken",
    "retrying": "probeert opnieuw",
    "Prowlarr is fetched once the laptop is plugged in.":
        "Prowlarr wordt opgehaald zodra de laptop aan de lader ligt.",
    "AirGrabber couldn't get Prowlarr. It tries again by itself.":
        "AirGrabber kon Prowlarr niet ophalen. Het probeert het zelf opnieuw.",
    "Windows' Smart App Control blocks Prowlarr, so it can't start.":
        "Slimme app-beheer van Windows blokkeert Prowlarr, dus het kan niet starten.",
    "Prowlarr stopped. AirGrabber starts it again by itself.":
        "Prowlarr is gestopt. AirGrabber start het zelf opnieuw.",
    "FlareSolverr is fetched once the laptop is plugged in.":
        "FlareSolverr wordt opgehaald zodra de laptop aan de lader ligt.",
    "AirGrabber couldn't get FlareSolverr. It tries again by itself.":
        "AirGrabber kon FlareSolverr niet ophalen. Het probeert het zelf opnieuw.",
    "Windows' Smart App Control blocks FlareSolverr, so it can't start.":
        "Slimme app-beheer van Windows blokkeert FlareSolverr, dus het kan niet starten.",
    "FlareSolverr stopped. AirGrabber starts it again by itself.":
        "FlareSolverr is gestopt. AirGrabber start het zelf opnieuw.",
    "FlareSolverr isn't available for this computer.":
        "FlareSolverr is niet beschikbaar voor deze computer.",
    "This computer leaves the background work to another one.":
        "Deze computer laat het werk op de achtergrond aan een andere over.",
    "More sites aren't available in the Docker image yet.":
        "Meer sites zijn nog niet beschikbaar in het Docker-image.",
    "{title}: several releases were tried and none arrived. AirGrabber leaves the last one in your download program.":
        "{title}: er zijn meerdere releases geprobeerd en geen kwam binnen. AirGrabber laat de laatste in je downloadprogramma staan.",
    "Several releases were tried and none arrived.":
        "Er zijn meerdere releases geprobeerd en geen kwam binnen.",
    "{names} can't be reached from this PC right now. AirGrabber tries again by itself.":
        "{names} is vanaf deze pc nu niet te bereiken. AirGrabber probeert het zelf opnieuw.",
    "These sites can't be reached from this PC right now: {names}. AirGrabber tries again by itself.":
        "Deze sites zijn vanaf deze pc nu niet te bereiken: {names}. AirGrabber probeert het zelf opnieuw.",
    "More sites work only with AirGrabber's own Prowlarr.":
        "Meer sites werken alleen met de eigen Prowlarr van AirGrabber.",
    "AirGrabber couldn't switch that. Try again.":
        "AirGrabber kon dat niet omzetten. Probeer het opnieuw.",
    # Settings → Pages (app/ui/settings_hide.py)
    "Languages to hide": "Talen om te verbergen",
    "Films and series first made in a ticked language are left out of Movies and Discover. Search still finds them.":
        "Films en series die oorspronkelijk in een aangevinkte taal zijn gemaakt, staan niet in "
        "Films en Ontdekken. Zoeken vindt ze nog wel.",
    "Genres to hide": "Genres om te verbergen",
    "Films and series of a ticked genre are left out of Movies and Discover. Search still finds them.":
        "Films en series van een aangevinkt genre staan niet in Films en Ontdekken. Zoeken "
        "vindt ze nog wel.",
    # Hidden languages and genres (app/services/discover_hide.py)
    "Tamil": "Tamil",
    "Telugu": "Telugu",
    "Malayalam": "Malayalam",
    "Kannada": "Kannada",
    "Bengali": "Bengaals",
    "Cantonese": "Kantonees",
    "Chinese": "Chinees",
    "Filipino": "Filipijns",
    "Marathi": "Marathi",
    "Persian": "Perzisch",
    "Punjabi": "Punjabi",
    "Thai": "Thais",
    "Urdu": "Urdu",
    "Vietnamese": "Vietnamees",
    "Science Fiction": "Sciencefiction",
    "TV Movie": "Tv-film",
    "Action & Adventure": "Actie en avontuur",
    "Kids": "Kinderen",
    "News": "Nieuws",
    "Reality": "Reality",
    "Soap": "Soap",
    "Talk": "Praatprogramma",
    "War & Politics": "Oorlog en politiek",
    # The download journey (app/services/journey.py).
    "No good release was found.": "Geen goede release gevonden.",
    "The torrent program reports a problem.": "Het torrentprogramma meldt een probleem.",
    "The download is paused.": "De download is gepauzeerd.",
    "The torrent program never picked it up.": "Het torrentprogramma heeft hem nooit opgepakt.",
    "It held a program · trying another.": "Er zat een programma in · een andere wordt geprobeerd.",
    "It held a program and was removed.": "Er zat een programma in en hij is verwijderd.",
    "Automatic downloads are paused.": "Automatisch downloaden staat op pauze.",
    "No good release yet.": "Nog geen goede release.",
    "MediaForge isn't sure what this is.": "MediaForge weet niet zeker wat dit is.",
    "Sort it out in MediaForge.": "Los dit op in MediaForge.",
    "{names} didn't answer": "{names} gaf geen antwoord",
    "Didn't answer. Tried again in {minutes} min.": "Gaf geen antwoord. Over {minutes} min opnieuw geprobeerd.",
    "This AirGrabber has no phone app to hand out just now, so try again later.":
        "Deze AirGrabber heeft nu geen telefoonapp om door te geven, probeer het later opnieuw.",
    "It stopped · trying another.": "Gestopt · een andere wordt geprobeerd.",
    "It starts in {language}. English is in the file too.": "Begint in het {language}. Engels zit ook in het bestand.",
    "It's in {language}, with no English sound.": "Het is in het {language}, zonder Engels geluid.",
    "{n} episodes start in {language}. English is in the files too.": "{n} afleveringen beginnen in het {language}. Engels zit ook in de bestanden.",
    "{n} episodes are in {language}, with no English sound.": "{n} afleveringen zijn in het {language}, zonder Engels geluid.",
    "AirGrabber's database": "De database van AirGrabber",
    "AirGrabber found damage in its database. Restart it and it is repaired.": "AirGrabber vond schade in de database. Start het opnieuw op, dan wordt die hersteld.",
    "AirGrabber found damage in its database and repaired it. Nothing you made was lost.": "AirGrabber vond schade in de database en heeft die hersteld. Er is niets van jou verloren gegaan.",
    "AirGrabber found damage in its database and repaired it. Some episode lists are being fetched again.": "AirGrabber vond schade in de database en heeft die hersteld. Sommige afleveringslijsten worden opnieuw opgehaald.",
    "Paired phones were forgotten for safety: pair them again, and check under People who may do what.": "Gekoppelde telefoons zijn voor de veiligheid vergeten: koppel ze opnieuw en controleer onder Personen wie wat mag.",
    "AirGrabber found damage in its database and put back its newest backup. What changed since then may be missing.": "AirGrabber vond schade in de database en heeft de nieuwste back-up teruggezet. Wat sindsdien is veranderd, kan ontbreken.",
    "AirGrabber found damage in its database that it couldn't repair, so it started a new one. The damaged file is kept beside it.": "AirGrabber vond schade in de database die niet te herstellen was, dus is er een nieuwe gemaakt. Het beschadigde bestand blijft ernaast bewaard.",
    "The old download couldn't be removed, so remove it yourself.":
        "De oude download kon niet worden verwijderd, verwijder hem zelf.",
    "That download has finished, so it can't be replaced.":
        "Die download is klaar en kan dus niet worden vervangen.",
    "You already have this one, so choose another.": "Je hebt deze al, kies dus een andere.",
    "{label} · replaces a stuck download": "{label} · vervangt een vastgelopen download",
    "It stopped, and no other release was found.":
        "Gestopt, en er is geen andere release gevonden.",
    "This is the test copy; it doesn't update itself.":
        "Dit is de testkopie; die werkt zichzelf niet bij.",
    "This is the test copy: starting with Windows is left to your normal AirGrabber.":
        "Dit is de testkopie: opstarten met Windows is aan je gewone AirGrabber.",
    "This is the test copy: it leaves qBittorrent's settings alone.":
        "Dit is de testkopie: die blijft van de instellingen van qBittorrent af.",
    "TMDB can't be reached just now, so only your library is shown.":
        "TMDB is even niet bereikbaar, dus je ziet alleen je bibliotheek.",
    "Waiting on your shelf": "Wacht op je plank",
    "Finish what you started": "Maak af waar je mee begon",
    "Coming back soon": "Komt snel terug",
    "Hidden gems for you": "Verborgen parels voor jou",
    "{n} episode left": "Nog {n} aflevering",
    "{n} episodes left": "Nog {n} afleveringen",
    # The move off the Microsoft Store's Python (app/store_move.py)
    "AirGrabber couldn't move to the normal Python": "AirGrabber kon niet naar de gewone Python verhuizen",
    "Try moving again": "Opnieuw proberen te verhuizen",
    "AirGrabber restarts and tries to move to the normal Python again.":
        "AirGrabber start opnieuw op en probeert nogmaals naar de gewone Python te verhuizen.",
    "AirGrabber couldn't get the normal Python (it needs Windows' app installer for that), so it stays on the Microsoft Store's Python. Your library is untouched.":
        "AirGrabber kon de gewone Python niet ophalen (daarvoor is het installatieprogramma voor apps van Windows nodig), dus het blijft op de Python van de Microsoft Store. Je bibliotheek is niet aangeraakt.",
    "The parts AirGrabber needs couldn't be installed on the normal Python (is the internet connection working?), so it stays on the Microsoft Store's Python. Your library is untouched.":
        "De onderdelen die AirGrabber nodig heeft konden niet op de gewone Python worden gezet (werkt de internetverbinding?), dus het blijft op de Python van de Microsoft Store. Je bibliotheek is niet aangeraakt.",
    "Your library couldn't be copied to the normal Python, so AirGrabber stays on the Microsoft Store's Python. Nothing was lost.":
        "Je bibliotheek kon niet naar de gewone Python worden gekopieerd, dus AirGrabber blijft op de Python van de Microsoft Store. Er is niets verloren gegaan.",
    "This PC already has another AirGrabber library besides the one the Microsoft Store's Python uses, so nothing was moved. Install AirGrabber again with its installer to choose.":
        "Deze pc heeft al een andere AirGrabber-bibliotheek naast die van de Python van de Microsoft Store, dus er is niets verhuisd. Installeer AirGrabber opnieuw met het installatieprogramma om te kiezen.",
    "The normal Python is ready, but AirGrabber couldn't start on it, so it stays on the Microsoft Store's Python.":
        "De gewone Python staat klaar, maar AirGrabber kon er niet op starten, dus het blijft op de Python van de Microsoft Store.",
    "AirGrabber couldn't move to the normal Python, so it stays on the Microsoft Store's Python. Your library is untouched.":
        "AirGrabber kon niet naar de gewone Python verhuizen, dus het blijft op de Python van de Microsoft Store. Je bibliotheek is niet aangeraakt.",
    "There is no failed move to the normal Python to try again.":
        "Er is geen mislukte verhuizing naar de gewone Python om opnieuw te proberen.",
    # Install AirGrabber again (app/services/reinstall.py)
    "Repair the install": "Installatie herstellen",
    "Something doesn't work right, for instance the player can't start? Installing the latest version again often fixes it.":
        "Werkt er iets niet goed, bijvoorbeeld omdat de speler niet start? Als je de nieuwste versie opnieuw installeert, is dat vaak opgelost.",
    "Install AirGrabber again…": "AirGrabber opnieuw installeren…",
    "Install AirGrabber again?": "AirGrabber opnieuw installeren?",
    "AirGrabber closes, installs the latest version again (with VLC if it is missing), keeps your library and settings, and opens again.":
        "AirGrabber sluit, installeert de nieuwste versie opnieuw (met VLC als dat ontbreekt), houdt je bibliotheek en instellingen en gaat weer open.",
    "Install again": "Opnieuw installeren",
    "This AirGrabber can't be installed again from here.": "Deze AirGrabber kan hier niet opnieuw worden geïnstalleerd.",
    "Close the video player first, then install AirGrabber again.": "Sluit eerst de videospeler en installeer AirGrabber dan opnieuw.",
    "The installer window couldn't be opened, so nothing was changed.":
        "Het venster van het installatieprogramma kon niet worden geopend, dus er is niets veranderd.",
    "That person isn't in AirGrabber any more, so ask who is watching again.":
        "Die persoon staat niet meer in AirGrabber, dus vraag opnieuw wie er kijkt.",
    "Give the place a name.":
        "Geef de plek een naam.",
    "Two places have the same name, so give one of them another name.":
        "Twee plekken hebben dezelfde naam, dus geef een van beide een andere naam.",
    "Choose a folder for shows or for films.":
        "Kies een map voor series of voor films.",
    "MediaForge watches that folder, so what is moved there would be found again. Choose another one.":
        "MediaForge houdt die map in de gaten, dus wat daarheen gaat wordt opnieuw gevonden. Kies een andere.",
    "That's too many places, so remove one first.":
        "Dat zijn te veel plekken, dus haal er eerst een weg.",
    "AirGrabber can't read those places, so update the app and try again.":
        "AirGrabber kan die plekken niet lezen, dus werk de app bij en probeer het opnieuw.",
    "It is all in {place} already.":
        "Alles staat al in {place}.",
    "You haven't watched any of it yet, so there is nothing to move.":
        "Je hebt er nog niets van gezien, dus er is niets om te verplaatsen.",
    "AirGrabber has no files of this to move.":
        "AirGrabber heeft hier geen bestanden van om te verplaatsen.",
    "{place} has no folder for shows.":
        "{place} heeft geen map voor series.",
    "{place} has no folder for films.":
        "{place} heeft geen map voor films.",
    "There was nothing AirGrabber could move.":
        "AirGrabber kon niets verplaatsen.",
    "It was stopped. What was already moved stays moved, and History can undo it.":
        "Het is gestopt. Wat al verplaatst was blijft verplaatst, en in Geschiedenis kun je het ongedaan maken.",
    "AirGrabber was closed while it moved. What was moved is in History.":
        "AirGrabber werd gesloten tijdens het verplaatsen. Wat verplaatst is staat in Geschiedenis.",
    "MediaForge is busy with something else, so try again in a moment.":
        "MediaForge is met iets anders bezig, dus probeer het zo nog eens.",
    "A folder didn't answer in time, so nothing was moved. Try again in a moment.":
        "Een map antwoordde niet op tijd, dus er is niets verplaatst. Probeer het zo nog eens.",
    "Something went wrong while moving, so check History for what was moved.":
        "Er ging iets mis tijdens het verplaatsen, dus kijk in Geschiedenis wat er verplaatst is.",
    "That place isn't in the list any more, so choose another one.":
        "Die plek staat niet meer in de lijst, dus kies een andere.",
    "Something of it is playing right now, so wait until it has stopped.":
        "Er wordt nu iets van afgespeeld, dus wacht tot het gestopt is.",
    "Another move is going, so wait until it has finished.":
        "Er loopt al een andere verplaatsing, dus wacht tot die klaar is.",
    "Some of it is in that place already, so choose what to do with those.":
        "Een deel staat al op die plek, dus kies wat je daarmee wilt doen.",
    "MediaForge is still starting, so try again in a moment.":
        "MediaForge is nog aan het starten, dus probeer het zo nog eens.",
    "Plex doesn't answer, so try again in a moment.":
        "Plex antwoordt niet, dus probeer het zo nog eens.",
    "AirGrabber doesn't know that move any more.":
        "AirGrabber kent die verplaatsing niet meer.",
    "That isn't a magnet link AirGrabber can use, so paste a link that starts with magnet:.":
        "Dat is geen magneetlink die AirGrabber kan gebruiken, dus plak een link die met magnet: begint.",
    "{program} already has that download.":
        "{program} heeft die download al.",
    "{program} doesn't answer, so try again in a moment.":
        "{program} antwoordt niet, dus probeer het zo nog eens.",
    "{program} turned that link down, so check that it is a whole magnet link.":
        "{program} wees die link af, dus controleer of het een complete magneetlink is.",
    "AirGrabber couldn't hand that link to your torrent program, so try again.":
        "AirGrabber kon die link niet aan je torrentprogramma geven, dus probeer het opnieuw.",
    # app/services/delete_files.py, app/services/phone/delete_files.py (Delete files, 2026-12-28)
    "AirGrabber has no files of this to delete.":
        "AirGrabber heeft hier geen bestanden van om te verwijderen.",
    "None of its files can be reached from this PC, so there is nothing to delete.":
        "Geen enkel bestand ervan is vanaf deze pc te bereiken, dus er is niets om te verwijderen.",
    "You haven't watched any of it yet, so there is nothing to delete.":
        "Je hebt er nog niets van gezien, dus er is niets om te verwijderen.",
    "There was nothing AirGrabber could delete.":
        "AirGrabber had niets om te verwijderen.",
    "These files aren't on the same drive as their Deleted folder, so AirGrabber can't delete them safely.":
        "Deze bestanden staan niet op dezelfde schijf als hun map Verwijderd, dus AirGrabber kan ze niet veilig verwijderen.",
    "It was stopped. What was already deleted stays in Deleted, and you can put it back.":
        "Het is gestopt. Wat al verwijderd was blijft in Verwijderd staan, en je kunt het terugzetten.",
    "AirGrabber was closed while it deleted. What was deleted is in Deleted files.":
        "AirGrabber werd afgesloten tijdens het verwijderen. Wat verwijderd is, staat in Verwijderde bestanden.",
    "A folder didn't answer in time, so nothing was deleted. Try again in a moment.":
        "Een map antwoordde niet op tijd, dus er is niets verwijderd. Probeer het zo meteen opnieuw.",
    "Something went wrong while deleting, so check Deleted files for what was deleted.":
        "Er ging iets mis tijdens het verwijderen, dus kijk in Verwijderde bestanden wat er verwijderd is.",
    "Nothing was deleted.": "Er is niets verwijderd.",
    "Season {number}": "Seizoen {number}",
    "A title from your library": "Een titel uit je bibliotheek",
    "Another delete or move is going, so wait until it has finished.":
        "Er loopt al een verwijdering of verplaatsing, dus wacht tot die klaar is.",
    "AirGrabber doesn't know that any more.": "AirGrabber kent dat niet meer.",
    "Something else has their names now, so nothing was put back. They are still in Deleted.":
        "Iets anders heeft hun namen nu, dus er is niets teruggezet. Ze staan nog in Verwijderd.",
    "This AirGrabber doesn't check itself after an update.":
        "Deze AirGrabber controleert zichzelf niet na een update.",
    "AirGrabber is still checking or repairing, so try again in a moment.":
        "AirGrabber is nog aan het controleren of herstellen, dus probeer het zo nog eens.",
    "That isn't missing any more.": "Dat ontbreekt niet meer.",
    "It didn't work. Try Install AirGrabber again…, which sets everything up once more.":
        "Het is niet gelukt. Probeer AirGrabber opnieuw installeren…, dat zet alles nog een keer klaar.",
    "Windows didn't get permission, so nothing was installed. Try Repair again and say yes.":
        "Windows kreeg geen toestemming, dus er is niets geïnstalleerd. Probeer Herstellen nog eens en zeg ja.",
    "Windows' app installer (winget) isn't available here, so install it yourself or use Install AirGrabber again….":
        "Het installatieprogramma van Windows (winget) is hier niet beschikbaar, dus installeer het zelf of gebruik AirGrabber opnieuw installeren….",
}
