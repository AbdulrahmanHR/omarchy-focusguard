"""What the personal model knows before the user has taught it anything.

Plain words per group, in English, Arabic, and Turkish. Each counts as weak
evidence: one is not enough to decide a window, and what the user teaches
outweighs all of them. Words that fit both groups are left out on purpose.
"""

from __future__ import annotations

SEED_WORDS = {
    "work": """
        lecture lectures lesson tutorial tutorials course courses exam exams midterm quiz homework assignment
        syllabus professor university faculty semester curriculum chapter textbook slides thesis dissertation
        proposal research paper papers journal conference citation references bibliography abstract survey ieee
        springer elsevier sciencedirect arxiv scholar researchgate pubmed doi zotero mendeley overleaf latex
        algorithm algorithms data structure structures dataset datasets hashing hash sorting graph graphs tree
        trees recursion complexity dynamic programming dijkstra bellman pointer array arrays linked stack queue
        heap leetcode hackerrank codeforces kaggle python java javascript typescript rust golang kotlin compiler
        linux kernel bash shell docker kubernetes git github gitlab commit merge pull request issue issues debug
        debugging error exception stackoverflow overflow documentation docs api reference sdk library framework
        database sql postgresql sqlite query server backend frontend deploy config install regex json yaml
        machine learning neural network networks regression classification clustering gradient transformer
        pytorch tensorflow sklearn numpy pandas matplotlib jupyter notebook colab model training statistics
        probability calculus algebra linear matrix matrices eigenvalues derivative integral theorem proof
        equation equations stochastic differential signal signals processing fourier filter filtering eeg
        physics chemistry biology organic anatomy engineering economics accounting mathematics math solved
        explained exercise exercises problem problems solution solutions lab report essay grammar vocabulary
        coursera udemy edx khan academy mit opencourseware 3blue1brown freecodecamp geeksforgeeks w3schools
        wikipedia spreadsheet presentation resume letter meeting agenda invoice project
        deadline notion obsidian anki flashcards revision review pdf docx pptx xlsx
        sheets quotation quote website redesign client customer employee payroll onboarding contract budget kpi
        nginx apache systemd systemctl journalctl htop logs log deploys deployment deployments production staging
        integration endpoint webhook figma wireframe wordpress shopify netlify vercel aws azure hosting domain dns
        sprint backlog kanban standup roadmap changelog localhost localhost8080 terminal
        cpp hpp ipynb csv tex bib vim nvim neovim emacs tmux ssh sudo pacman makefile cmake npm pip cargo
        moodle blackboard canvas classroom turnitin grammarly deepl chatgpt claude gemini copilot perplexity
        tokenizing tokenization encoding parsing parser tokens sentiment nlp nlu embedding embeddings llm
        minimax backtracking greedy heuristic heuristics optimization knapsack np polynomial binary boolean
        asymptotic invariant lemma corollary axiom hypothesis variance covariance bayes bayesian markov entropy
        wavelet spectrum spectral sampling electrode sensor sensors arduino raspberry circuit circuits voltage
        security cryptography encryption protocol tcp http networking operating systems architecture assembly
        accuracy precision recall confusion overfitting validation preprocessing apriori fpgrowth xgboost lightgbm
        methodology literature related section introduction conclusion peer reviewer submission manuscript
        toefl ielts gre academic writing essay internship career job jobs linkedin interview questions portfolio
        محاضرة محاضرات درس دروس شرح دورة امتحان اختبار مراجعة واجب جامعة دكتور الدكتور استاذ كلية رسالة
        ماجستير بحث ابحاث ورقة علمية خوارزمية خوارزميات برمجة تعلم تعليم رياضيات تفاضل تكامل جبر احصاء
        احتمالات فيزياء كيمياء احياء هندسة حل مسائل تمارين مسألة هياكل بيانات البيانات قواعد نحو ملخص
        مشروع تقرير مقرر فصل اسئلة
        ders dersi dersler dersleri konu konusu anlatım anlatımı sınav sınavı vize ödev ödevi üniversite
        üniversitesi hoca profesör tez tezi makale makalesi araştırma yüksek lisans algoritma algoritmalar
        algoritması veri yapıları madenciliği programlama yazılım matematik türev integral olasılık istatistik
        fizik kimya biyoloji mühendislik mühendisliği soru çözümü çözümleri çözümlü örnek örnekleri eğitim
        hata hatası entegrasyonu entegrasyon sunucu fatura toplantı iş ilanı başvuru sözleşme müşteri
        eğitimi rapor sunum proje projesi dergipark yöktez kaynak kaynakça makine öğrenmesi sinyal işleme
    """,
    "play": """
        gameplay walkthrough playthrough speedrun gaming gamer game games multiplayer esports streamer twitch
        stream boss raid loot ranked minecraft fortnite valorant dota counter strike csgo cs2 gta skyrim witcher
        cyberpunk elden zelda mario pokemon fifa efootball roblox league legends overwatch steam epic playstation
        xbox nintendo dlc mods montage trailer teaser movie movies film films cinema series season episode
        episodes netflix hulu disney prime hbo imdb letterboxd sitcom anime manga cartoon marvel spoiler spoilers
        ending cast actor actress celebrity gossip drama reaction reacts reacting prank pranks funny hilarious
        comedy standup joke jokes meme memes compilation fails fail satisfying asmr mukbang vlog vlogs vlogger
        challenge mrbeast shorts tiktok instagram reels facebook reddit twitter snapchat threads pinterest
        9gag imgur tumblr bluesky mastodon music song songs lyrics lyric album official remix playlist concert cover acoustic karaoke spotify
        soundcloud rap pop hiphop dj football soccer basketball nba nfl uefa champions highlights goals goal
        match derby transfer transfers messi ronaldo madrid barcelona liverpool arsenal chelsea ufc boxing
        wrestling wwe formula f1 travel food recipe recipes cooking street supercar cars unboxing haul outfit
        shopping amazon deals documentary mystery mysteries unsolved scary horror podcast celebrities
        ancient facts tier
        chess lichess sudoku wordle solitaire puzzle charm boss bosses build builds loadout quest quests
        fextralife fandom ign gamespot kotaku polygon metacritic rottentomatoes patch leaderboard clan guild
        lol tft hearthstone genshin terraria stardew silksong hollow knight zelda diablo doom halo
        crunchyroll shahid osn puhutv exxen gain blutv iptv livestream viral trending feed timeline stories
        concert festival tour vinyl playlists mixtape lofi gym workout fitness football standings fixtures lineup
        sneakers fashion makeup horoscope tattoo pets cats dogs cat dog cute
        لعبة العاب ألعاب جيمبلاي تختيم ماين كرافت ببجي فيلم افلام أفلام مسلسل مسلسلات حلقة الحلقة الموسم
        اعلان مترجم كوميدي كوميديا مضحك مضحكة ضحك مقلب مقالب تحدي فلوق اغنية أغنية اغاني أغاني كليب البوم
        فيديو كليب كرة القدم مباراة اهداف أهداف ملخص مباراة الدوري ابطال أبطال الهلال النصر ريال برشلونة
        ليفربول ميسي رونالدو وثائقي قصة قصص رعب غرائب اسرار طبخ وصفة مطاعم سفر رحلة بودكاست انمي أنمي
        oyun oyunu oyunları oynanış bölüm bölümü dizi dizisi sezon film filmi fragman fragmanı izle komik
        komedi şaka şakası eğlence eğlenceli şarkı şarkısı şarkıları müzik klip klibi konser maç maçı özeti
        gol golleri goller futbol galatasaray fenerbahçe beşiktaş trabzonspor transferi derbi süper lig magazin
        yemek tarifi gezi vlogu tepki belgesel korku gizem
    """,
    "neutral": """
        settings preferences untitled blank homepage login logout signin password passwords verification authenticator
        downloads trash bookmarks extensions bluetooth wifi volume battery printer calculator clock
        history profile reset forgot confirm captcha permission permissions update updates
        weather translate dashboard
        اعدادات إعدادات تسجيل الدخول التنزيلات الطقس ترجمة
        ayarlar ayarları giriş yap indirilenler hava durumu çeviri şifre
    """,
}

# Whole titles that mean "nothing yet", whatever the app.
NEUTRAL_TITLES = frozenset(
    {"", "new tab", "untitled", "home", "settings", "whatsapp", "about:blank", "start page", "speed dial",
     "history", "downloads", "bookmarks", "extensions", "youtube", "google", "gmail", "telegram", "slack", "yeni sekme", "علامة تبويب جديدة"}
)

# App classes (matched as whole words of the class) with an obvious purpose.
# Each one's group follows from its activity. Ones that are not clearly any
# activity are only given a group below.
SEED_ACTIVITY_APPS = {
    "coding": "code codium vscode vscodium cursor windsurf zed jetbrains idea pycharm webstorm clion goland rider phpstorm "
              "rubymine rustrover datagrip studio androidstudio sublime geany kate neovide nvim vim emacs helix lapce t3code terminal agent "
              "kitty alacritty foot ghostty wezterm konsole ptyxis tilix terminator xterm warp tmux dbeaver postman insomnia bruno "
              "github gitlab bitbucket codeberg colab jupyter jupyterlab wireshark virtualbox gitkraken lazygit meld arduino godot "
              "docker stackoverflow replit codepen codesandbox vercel netlify claude",
    "writing": "onlyoffice desktopeditors libreoffice soffice writer impress calc wps word excel powerpoint overleaf texstudio "
               "texmaker lyx typora marktext ghostwriter apostrophe obsidian logseq notion xournalpp joplin zettlr abiword "
               "gnumeric focuswriter manuskript scrivener grammarly gamma docs sheets slides texteditor gedit",
    "studying": "zotero mendeley okular evince zathura papers sioyek foliate calibre anki matlab rstudio octave geogebra "
                "maple mathematica labplot moodle canvas blackboard classroom coursera udemy edx khanacademy duolingo quizlet "
                "brilliant memrise busuu leetcode hackerrank arxiv scholar kiwix stellarium",
    "working": "teams zoom webex meet gimp inkscape blender krita darktable rawtherapee figma penpot canva kdenlive shotcut "
               "davinci resolve audacity ardour reaper freecad kicad scribus drawio trello asana jira linear clickup monday "
               "miro planner calendar todoist clockify toggl salesforce hubspot linkedin",
    "playing": "steam lutris heroic minecraft retroarch gamescope bottles prismlauncher prism polymc epicgames epicgameslauncher "
               "itch roblox chess lichess gog battlenet ubisoft origin eadesktop faugus minigalaxy ryujinx yuzu pcsx2 rpcs3 dolphinemu "
               "duckstation ppsspp mgba supertuxkart wesnoth minetest luanti openttd 0ad sober playonlinux mangohud geforcenow",
    "watching": "youtube netflix twitch stremio kodi jellyfin plex plexmediaplayer popcorn mpv vlc freetube celluloid totem showtime smplayer "
                "haruna clapper spotify music tidal deezer soundcloud rhythmbox lollypop elisa strawberry amberol cider "
                "primevideo disneyplus hulu hbomax crunchyroll shahid vimeo dailymotion",
    "browsing": "instagram reddit tiktok facebook twitter bluesky mastodon tuba threads pinterest tumblr 9gag newsflash "
                "liferea akregator feedly amazon ebay aliexpress trendyol hepsiburada",
    "messaging": "whatsapp telegram telegramdesktop signal discord vesktop webcord slack thunderbird betterbird geary evolution "
                 "kmail mailspring gmail outlook protonmail tutanota element fractal nheko cinny messenger viber skype mattermost "
                 "zulip rocketchat ferdium franz hexchat dino gajim wechat line jitsi",
    "worship": "quran quranreader muezzin prayer salah azan adhan khushu bible bibletime xiphos ezra torah sefaria muslimpro dhikr tarteel",
    "errands": "gnucash kmymoney homebank skrooge firefly banking paypal wise revolut maps marble",
}

# These open anything, so they say less about what is in them.
SEED_VIEWER_APPS = frozenset(
    "mpv vlc celluloid totem showtime smplayer haruna clapper youtube okular evince zathura papers sioyek".split()
)

# Apps that belong to a group but to no activity.
SEED_APPS = {
    "neutral": "nautilus thunar dolphin nemo pcmanfm pavucontrol settings calculator blueman nm keyring polkit fileroller "
               "systemmonitor btop htop wiremix impala bluetui 1password bitwarden keepassxc seahorse baobab gparted timeshift",
}

# Inside a group, words that point at one activity rather than the others. A
# word that no other group uses also counts toward the group itself.
SEED_ACTIVITY_WORDS = {
    "coding": """
        git github gitlab bitbucket codeberg commit commits merge pull request requests issue issues repo repository branch rebase
        diff patch debug debugger debugging error exception traceback segfault stack overflow stackoverflow docker dockerfile
        kubernetes kubectl server backend frontend fullstack deploy deploys deployment deployments staging production build config
        install bash zsh shell script scripts scripting kernel compiler sdk api apis endpoint webhook library framework package
        packages npm npmjs pip pypi cargo crates pacman aur apt brew yay makefile cmake gradle maven vim nvim neovim emacs tmux ssh
        sudo root systemd systemctl journalctl nginx apache localhost localhost8080 dns database postgresql postgres mysql sqlite
        mongodb redis sql query schema migration documentation docs readme changelog release python java javascript typescript rust
        golang kotlin swift php ruby cpp hpp css html jsx tsx json yaml toml xml py js ts rs qml sh react vue angular svelte
        nextjs nodejs node django flask fastapi laravel spring tailwind graphql regex function class variable async const import
        module plugin extension program programming developer developers devtools console logs log htop terminal netlify vercel
        aws azure heroku cloudflare hosting domain linux ubuntu arch hyprland quickshell omarchy refactor unittest pytest lint ci
        workflow workflows actions pipeline jenkins playground codepen replit jsfiddle claude copilot chatgpt llm prompt agent agents
        crash bug bugs fix fixes feat feature hotfix breakpoint notebook colab huggingface kaggle pytorch tensorflow wireshark
        arduino raspberry firmware driver drivers binary compile compiling lsp autocomplete codebase w3schools mdn geeksforgeeks
        برمجة برمجية كود مبرمج مطور خطأ سيرفر تطبيقات
        yazılım yazılımcı programlama kodlama kod hata hatası entegrasyonu entegrasyon sunucu geliştirici eklenti sürüm
        localhost3000 merged vite webpack eslint prettier redux orm regex101 askubuntu devdocs crates lua haskell elixir zig nix ansible terraform grafana
    """,
    "writing": """
        document documents docx odt rtf tex bib typ pptx odp xlsx ods csv spreadsheet spreadsheets sheet sheets workbook
        presentation presentations slide slides deck thesis dissertation manuscript draft drafts essay report reports proposal
        paragraph abstract introduction conclusion chapter outline references bibliography citation citations latex overleaf
        markdown md notes note journal diary template word writer impress calc editing revised rev submission resume cv
        letter cover grammarly paraphrase paraphrasing rewrite proofreading proofread wordcount canvas gamma prezi final v2 v3
        dokümanlar slaytlar tablolar مستندات جداول
        رسالة تقرير بحث مسودة عرض تقديمي مستند ملاحظات مقدمة خاتمة مقال كتابة
        tez tezi taslak rapor raporu sunum sunumu belge belgesi ödev makale özet notlar giriş sonuç yazım
        footnote footnotes appendix essayist wordpad notepad untitled1 zettelkasten memo
    """,
    "studying": """
        lecture lectures lesson lessons tutorial tutorials course courses exam exams midterm quiz quizzes homework assignment
        assignments syllabus professor university faculty college school semester curriculum textbook chapter thesis paper papers
        research conference survey ieee springer elsevier sciencedirect arxiv scholar researchgate pubmed jstor doi zotero
        mendeley algorithm algorithms data structure structures hashing hash sorting tree trees graph graphs recursion complexity
        dijkstra bellman leetcode hackerrank codeforces regression classification clustering gradient neural probability
        statistics calculus algebra geometry trigonometry linear matrix matrices eigenvalues derivative derivatives integral
        integrals theorem proof lemma equation equations stochastic differential fourier laplace wavelet physics quantum mechanics
        thermodynamics chemistry organic biology anatomy physiology genetics economics microeconomics macroeconomics accounting
        psychology philosophy mathematics math maths engineering history explained explanation introduction intro beginner
        beginners basics fundamentals crash learn learning exercise exercises practice problem problems solved solution solutions
        example examples coursera udemy edx khan academy mit opencourseware ocw 3blue1brown freecodecamp geeksforgeeks wikipedia
        encyclopedia britannica anki flashcards flashcard deck quizlet revision review study studying student students moodle
        blackboard classroom turnitin toefl ielts gre sat duolingo vocabulary grammar pronounce pronunciation language phrases
        verbs dictionary definition meaning knapsack np polynomial entropy bayes markov apriori fpgrowth methodology literature
        peer reviewer lab experiment worksheet lecture01 sınıf
        محاضرة محاضرات درس دروس شرح دورة كورس امتحان اختبار مراجعة واجب جامعة دكتور الدكتور استاذ كلية ماجستير ابحاث ورقة
        علمية خوارزمية خوارزميات تعلم تعليم رياضيات تفاضل تكامل جبر احصاء احتمالات فيزياء كيمياء احياء مسائل اشارات إشارات
        الاشارات الإشارات نظم معالجة تحويل فورييه فاينل ميد كويز مصفوفات متتابعات دوال تمارين مسألة هياكل قواعد نحو ملخص
        مقرر فصل اسئلة هندسة مفردات منهج
        ders dersi dersler dersleri konu konusu anlatım anlatımı sınav sınavı vize ödevi üniversite üniversitesi hoca profesör
        araştırma yüksek lisans algoritma algoritmalar algoritması yapıları madenciliği matematik türev integral olasılık
        istatistik fizik kimya biyoloji tarih soru sorular çözümü çözümleri çözümlü örnek örnekleri dergipark yöktez kaynakça
        eğitim eğitimi öğrenme öğren tyt ayt kpss yds yökdil ingilizce kelime
        masterclass codecademy datacamp symbolab wolframalpha desmos chegg sparknotes lecturer seminar syllabi
    """,
    "working": """
        meeting meetings meet calendar agenda standup sprint backlog kanban roadmap board boards milestone deadline task tasks todo
        planner planning plan schedule project projects invoice invoices budget contract contracts client clients customer
        customers employee employees payroll onboarding hr recruiting recruitment candidate kpi okr crm sales leads campaign
        marketing seo analytics quotation quote purchase order vendor stakeholder timesheet expense expenses quarterly strategy
        job jobs career careers linkedin internship interview portfolio vacancy jira confluence trello asana clickup monday
        basecamp miro teams zoom webex conference sharepoint salesforce hubspot admin wordpress shopify figma wireframe
        mockup logo banner poster branding layer layers psd xcf svg blend rgb timeline render website redesign
        ميزانية مشروع فاتورة اجتماع وظيفة وظائف عقد عميل عملاء موظف موظفين سيرة تصميم خطة جدول مهام مقابلة تقويم
        proje projesi fatura toplantı toplantısı iş ilanı ilanları başvuru sözleşme müşteri özgeçmiş bütçe teklif personel
        görev görevler plan tasarım kariyer mülakat pazarlama takvim takvimi insan kaynakları izin talebi
        notetaker calendly doodle docusign workday bamboohr zendesk intercom servicenow airtable smartsheet reschedule availability shift shifts headcount
    """,
    "playing": """
        gameplay walkthrough playthrough speedrun gaming gamer game games multiplayer singleplayer coop esports boss bosses
        raid loot loadout ranked minecraft fortnite valorant dota counter strike csgo cs2 gta skyrim witcher cyberpunk elden zelda
        mario pokemon fifa efootball roblox league legends lol tft overwatch apex pubg warzone steam epic playstation ps5 xbox
        nintendo switch dlc mods modpack chess lichess sudoku wordle solitaire tetris minesweeper puzzle charm builds quest quests
        fextralife ign gamespot leaderboard clan guild hearthstone genshin terraria stardew silksong hollow knight diablo
        doom halo sims civilization factorio rimworld baldur hades fallout assassin creed lutris heroic achievement achievements
        lobby matchmaking respawn checkpoint speedrunner rpg fps mmorpg roguelike indie launcher crossword nuzlocke
        لعبة لعبه العاب ألعاب جيمبلاي تختيم ماين كرافت ببجي بلايستيشن فورتنايت شطرنج
        oyun oyunu oyunları oynanış oynuyoruz seviye satranç bulmaca espor
        rocket subnautica celeste cuphead portal skyrim bioshock borderlands payday rust palworld helldivers balatro hogwarts resident evil tekken mortal kombat warcraft starcraft runescape osu geoguessr nexusmods speedrun protondb howlongtobeat emulator trophy trophies tier tournament checkmate
    """,
    "watching": """
        movie movies film films cinema series season episode episodes ep netflix hulu disney prime hbo max imdb letterboxd sitcom
        anime manga cartoon marvel trailer teaser cast actor scene scenes reaction reacts reacting funny hilarious comedy
        standup joke jokes compilation prank pranks fails satisfying asmr mukbang vlog vlogs shorts mrbeast challenge clip clips
        music song songs lyrics lyric album remix playlist mix concert live cover acoustic karaoke spotify soundcloud rap pop rock
        lofi jazz beats radio relax relaxing soundtrack ost official video audio football soccer basketball nba nfl uefa champions highlights goals
        derby premier messi ronaldo madrid barcelona liverpool arsenal chelsea ufc wwe formula f1 grand prix tennis documentary
        mystery podcast interview talk show tonight twitch stream streaming streamer watch subtitles 1080p 720p bluray webrip mkv
        mp4 crunchyroll shahid dailymotion vimeo cooking recipe recipes travel tour unboxing
        فيلم افلام أفلام مسلسل مسلسلات حلقة الحلقة الموسم مترجم مدبلج كوميدي كوميديا مضحك مضحكة مقلب مقالب فلوق اغنية أغنية
        اغاني أغاني كليب البوم موسيقى كرة القدم مباراة اهداف أهداف الدوري ابطال أبطال ريال برشلونة وثائقي بودكاست انمي أنمي
        بث مباشر مشاهدة تحدي
        dizi dizisi sezon bölüm bölümü film filmi fragman fragmanı izle komik komedi şaka şarkı şarkısı şarkıları müzik klip
        klibi konser maç maçı özeti gol golleri futbol galatasaray fenerbahçe beşiktaş trabzonspor derbi süper lig belgesel
        canlı yayın altyazılı türkü
        eurovision oscars tv television officialvideo remastered mv boxset binge finale superbowl olympics championship standings lineup f1tv dazn bein mubi paramount peacock
    """,
    "browsing": """
        tiktok instagram reels facebook reddit twitter bluesky mastodon threads pinterest tumblr snapchat quora 9gag imgur feed
        timeline trending trends viral stories followers following hashtag meme memes gossip celebrity celebrities news breaking
        headlines bbc cnn reuters aljazeera guardian nytimes times politics election weather opinion blog lifestyle fashion makeup
        outfit horoscope shopping shop store amazon ebay aliexpress etsy ikea deals deal discount sale price prices cart wishlist
        buy sneakers clothes shoes laptop reviews best forum forums subreddit upvote comments thread hacker verge engadget
        techcrunch medium substack recipe recipes trendyol hepsiburada n11 sahibinden letgo noon jarir ekşi sözlük donanımhaber
        اخبار أخبار عاجل الجزيرة العربية تويتر فيسبوك انستقرام انستغرام تيك توك ريديت سناب تسوق متجر عروض سعر اسعار أسعار
        تخفيضات منتدى ترند موضة
        haber haberler haberleri son dakika gündem gündemi magazin alışveriş indirim fiyat fiyatı fiyatları ürün sepet sepetim
        hürriyet milliyet sabah sözcü ntv moda burç forumu yorumlar yorumları
        subreddits posts tweet tweets profile explore foryou fyp wired gizmodo buzzfeed dailymail independent telegraph economist bloomberg walmart target costco bestbuy zara shein temu asos nike adidas marketplace secondhand vinted
    """,
    "messaging": """
        inbox compose mail mails email emails gmail outlook yahoo protonmail thunderbird unread reply replied forwarded sent
        spam attachment whatsapp telegram signal messenger discord slack skype viber element chat chats message messages dm dms
        channel channels group call calling voice video general mention mentions typing server
        واتساب تيليجرام تلغرام رسائل محادثة محادثات دردشة البريد الوارد مكالمة ماسنجر
        gelen kutusu posta eposta mesaj mesajlar mesajları sohbet sohbetler arama görüşme yanıt
        hangouts imessage groupme noreply fwd conversation conversations
    """,
    "worship": """
        quran koran quranic surah sura surat ayah ayat juz tafsir tafseer tajweed recitation reciter recitations tilawah sheikh
        prayer prayers pray praying salah salat namaz fatiha baqarah kahf yaseen mulk rahman waqiah ikhlas adhan azan athan qibla dua duas supplication dhikr zikr adhkar tasbih
        ramadan taraweeh tahajjud khutbah khutba sermon sermons hadith hadiths bukhari sunnah seerah islamic mosque masjid mishary
        alafasy husary minshawi abdulbasit sudais maher muaiqly bible biblical gospel psalm psalms genesis exodus matthew
        verse verses scripture scriptures church mass worship hymn hymns rosary devotional devotion catholic christian jesus lord
        torah talmud synagogue shabbat tehillim gita bhagavad temple mantra puja sutra meditation
        قرآن القران القرآن سورة سوره تلاوة تلاوات آية ايات آيات تفسير تجويد مصحف المصحف جزء الشيخ القارئ خاشعة الفاتحة البقرة الكهف يس الملك الرحمن الواقعة الاخلاص اذان أذان
        صلاة الصلاة مواقيت دعاء ادعية أدعية اذكار أذكار الصباح والمساء خطبة الجمعة حديث احاديث البخاري السيرة النبوية رمضان
        التراويح قيام الليل المنشاوي الحصري العفاسي عبدالباسط السديس المعيقلي الانجيل الإنجيل ترنيمة ترانيم مزمور
        kuran kuranı kerim suresi sure ayet ayeti meal meali tefsir tilavet tilaveti hatim cüz namaz namazı vakti vakitleri ezan
        ezanı dua duası duaları zikir tesbih hutbe hutbesi vaaz hadis hadisi hadisler ilahi ilahiler diyanet cuma ramazan yasin
        islamicfinder bibleproject biblegateway youversion sefaria halakha vespers liturgy rosh gurbani
    """,
    "errands": """
        bank banking account balance statement transfer iban card payment payments pay bill bills electricity water gas utility
        paypal wise revolut mortgage loan insurance tax taxes refund booking bookings reservation reservations flight flights
        airline airlines boarding hotel hotels airbnb expedia skyscanner rental ticket tickets train bus appointment appointments
        clinic doctor hospital dentist pharmacy prescription patient vaccine passport visa permit residence residency license
        government gov municipality embassy consulate citizen citizenship form application renewal registration maps directions
        route navigation delivery tracking shipment parcel courier dhl ups fedex checkout receipt subscription lease rent landlord
        بنك البنك مصرف حساب رصيد تحويل بطاقة فاتورة فواتير الكهرباء المياه دفع سداد حجز حجوزات رحلة طيران فندق فنادق تذكرة
        تذاكر موعد مواعيد عيادة مستشفى طبيب صيدلية جواز تأشيرة اقامة إقامة رخصة وزارة الداخلية ابشر أبشر حكومة خرائط شحنة
        تتبع تأمين ضريبة
        banka bankası bankacılık hesap hesabım bakiye havale kart kartı ödeme ödemeler fatura faturası elektrik su doğalgaz
        rezervasyon bilet bileti uçak otobüs otel randevu randevusu hastane hastanesi doktor eczane reçete pasaport vize ikamet
        ruhsat ehliyet devlet kapısı edevlet belediye belediyesi nüfus vergi sigorta kargo takip gönderi haritalar abonelik kira
        chase hsbc barclays santander revolut n26 garanti ziraat akbank yapıkredi işbank rajhi irs dmv hmrc nhs uscis utilities broadband uber lyft ryanair pegasus trainline kayak openstreetmap waze
    """,
}
