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
        wikipedia spreadsheet presentation resume letter meeting agenda minutes invoice project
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
        calendar history account accounts profile reset forgot confirm captcha permission permissions update updates
        weather translate maps bank banking inbox compose dashboard
        اعدادات إعدادات تسجيل الدخول التنزيلات الطقس ترجمة خرائط بنك البريد الوارد
        ayarlar ayarları giriş yap indirilenler hava durumu çeviri haritalar banka gelen kutusu şifre
    """,
}

# Whole titles that mean "nothing yet", whatever the app.
NEUTRAL_TITLES = frozenset(
    {"", "new tab", "untitled", "home", "settings", "whatsapp", "about:blank", "start page", "speed dial",
     "history", "downloads", "bookmarks", "extensions", "youtube", "google", "gmail", "telegram", "slack", "yeni sekme", "علامة تبويب جديدة"}
)

# App classes (matched as whole words of the class) with an obvious purpose.
SEED_APPS = {
    "work": "onlyoffice desktopeditors libreoffice soffice overleaf zotero okular evince zathura papers obsidian "
            "anki jupyter jupyterlab matlab rstudio octave gimp inkscape blender dbeaver postman code codium vscode "
            "cursor zed jetbrains idea pycharm webstorm clion t3code texstudio xournalpp logseq notion wireshark "
            "github gitlab colab virtualbox teams zoom webex terminal agent kitty alacritty foot ghostty wezterm konsole t3code",
    "play": "steam lutris heroic minecraft retroarch gamescope bottles prismlauncher prism spotify youtube netflix twitch discord "
            "instagram reddit tiktok facebook stremio kodi jellyfin plex popcorn epicgames itch roblox vesktop",
    "neutral": "nautilus thunar dolphin nemo pavucontrol settings calculator blueman nm keyring polkit fileroller "
               "systemmonitor btop wiremix impala bluetui 1password bitwarden keepassxc whatsapp telegram signal",
}

# Inside a group, words that point at one activity rather than its sibling.
SEED_ACTIVITY_WORDS = {
    "studying": """
        lecture lectures lesson tutorial tutorials course courses exam exams midterm quiz homework assignment syllabus
        professor university faculty semester curriculum chapter textbook slides thesis dissertation proposal research
        paper papers journal conference citation references bibliography abstract survey ieee springer elsevier
        sciencedirect arxiv scholar researchgate pubmed doi zotero mendeley overleaf latex algorithm algorithms
        structures hashing sorting graphs recursion complexity dijkstra bellman leetcode regression classification
        clustering probability calculus algebra linear matrices eigenvalues integral theorem proof equations stochastic
        fourier wavelet physics chemistry biology anatomy economics mathematics math explained exercise exercises solved
        coursera udemy edx khan academy mit opencourseware 3blue1brown freecodecamp geeksforgeeks wikipedia anki
        flashcards revision moodle blackboard canvas classroom turnitin toefl ielts gre lemma knapsack np polynomial
        entropy bayes markov apriori fpgrowth methodology literature manuscript reviewer peer
        محاضرة محاضرات درس دروس شرح دورة امتحان اختبار مراجعة واجب جامعة دكتور الدكتور استاذ كلية رسالة ماجستير بحث
        ابحاث ورقة علمية خوارزمية خوارزميات تعلم رياضيات تفاضل تكامل جبر احصاء احتمالات فيزياء كيمياء احياء مسائل
        اشارات إشارات الاشارات الإشارات نظم معالجة تحويل فورييه فاينل ميد كويز مصفوفات متتابعات دوال
        تمارين مسألة هياكل قواعد نحو ملخص مقرر فصل
        ders dersi dersler dersleri konu konusu anlatım anlatımı sınav sınavı vize ödev ödevi üniversite üniversitesi
        hoca profesör tez tezi makale makalesi araştırma yüksek lisans algoritma algoritmalar algoritması yapıları
        madenciliği matematik türev integral olasılık istatistik fizik kimya biyoloji soru çözümü çözümleri dergipark
        yöktez kaynakça
    """,
    "working": """
        git github gitlab commit merge pull request issue issues debug docker kubernetes server backend frontend deploy
        config install bash shell kernel compiler sdk api cpp hpp py js ts rs vim nvim neovim emacs tmux ssh sudo pacman
        makefile cmake npm pip cargo stackoverflow overflow exception documentation database postgresql sqlite query
        spreadsheet xlsx invoice meeting agenda minutes deadline budget contract client customer report resume cv
        job jobs career linkedin internship interview portfolio jira trello asana slack teams zoom webex analytics
        sheets quotation quote website redesign employee payroll onboarding kpi nginx apache systemd systemctl journalctl
        htop logs log deploys deployment deployments production staging integration endpoint webhook figma wordpress
        shopify dns sprint backlog kanban standup roadmap terminal
        netlify vercel aws azure hosting domain release changelog plugin project localhost claude copilot
        ميزانية برمجة مشروع تقرير فاتورة اجتماع وظيفة وظائف عقد عميل سيرة
        hata hatası entegrasyonu entegrasyon sunucu yazılım programlama proje projesi rapor fatura toplantı iş ilanı ilanları başvuru sözleşme müşteri özgeçmiş
    """,
    "playing": """
        gameplay walkthrough playthrough speedrun gaming gamer game games multiplayer esports streamer twitch boss bosses
        raid loot loadout ranked minecraft fortnite valorant dota counter strike csgo cs2 gta skyrim witcher cyberpunk
        elden zelda mario pokemon fifa efootball roblox league legends lol tft overwatch steam epic playstation xbox
        nintendo dlc mods chess lichess sudoku wordle solitaire puzzle charm build builds quest quests fextralife ign
        gamespot patch leaderboard clan guild hearthstone genshin terraria stardew silksong hollow knight diablo doom halo
        lutris heroic achievement achievements lobby matchmaking server respawn
        لعبة العاب ألعاب جيمبلاي تختيم ماين كرافت ببجي بلايستيشن
        oyun oyunu oyunları oynanış oynuyoruz rehberi seviye satranç
    """,
    "chilling": """
        movie movies film films cinema series season episode episodes netflix hulu disney prime hbo imdb letterboxd
        sitcom anime manga cartoon marvel trailer teaser cast actor celebrity gossip drama reaction reacts funny hilarious
        comedy standup joke jokes meme memes compilation prank pranks fails satisfying asmr mukbang vlog vlogs shorts
        tiktok instagram reels facebook reddit twitter bluesky mastodon threads pinterest feed timeline trending stories
        music song songs lyrics album remix playlist concert cover acoustic karaoke spotify soundcloud rap pop lofi
        football soccer basketball nba nfl uefa champions highlights goals derby transfer transfers messi ronaldo madrid
        barcelona liverpool arsenal chelsea ufc formula f1 travel recipe recipes cooking street documentary mystery
        podcast celebrities shopping amazon ekşi sözlük
        فيلم افلام أفلام مسلسل مسلسلات حلقة الحلقة الموسم كوميدي كوميديا مضحك مضحكة مقلب مقالب فلوق اغنية أغنية اغاني
        أغاني كليب البوم كرة القدم مباراة اهداف أهداف الدوري ابطال أبطال ريال برشلونة وثائقي قصة قصص طبخ وصفة سفر
        بودكاست انمي أنمي
        dizi dizisi sezon film filmi fragman fragmanı izle komik komedi şaka şarkı şarkısı şarkıları müzik klip klibi
        konser maç maçı özeti gol golleri futbol galatasaray fenerbahçe beşiktaş trabzonspor derbi süper lig magazin
        yemek tarifi gezi belgesel
    """,
}
SEED_ACTIVITY_APPS = {
    "studying": "zotero okular evince zathura papers anki xournalpp texstudio overleaf jupyter jupyterlab matlab rstudio octave",
    "working": "onlyoffice desktopeditors libreoffice soffice code codium vscode cursor zed jetbrains idea pycharm webstorm "
               "clion t3code terminal agent kitty alacritty foot ghostty wezterm dbeaver postman gimp inkscape blender "
               "github gitlab teams zoom webex notion wireshark virtualbox",
    "playing": "steam lutris heroic minecraft retroarch gamescope bottles prismlauncher prism epicgames itch roblox chess",
    "chilling": "spotify youtube netflix twitch discord instagram reddit tiktok facebook stremio kodi jellyfin plex popcorn "
                "vesktop mpv vlc freetube",
}
