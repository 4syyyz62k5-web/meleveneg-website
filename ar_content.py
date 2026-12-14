"""Arabic for the compound pages.

Most buyers in Egypt search in Arabic ("اسعار كمبوند بادية"), and until now
every page on the site was English, so none of them could match. The Arabic
pages under /ar/ are built from the same database rows as the English ones;
this module supplies what the database does not have: Arabic names for the
compounds, developers and places, and Arabic wording for prices, unit types
and payment plans.

Names are the usual Arabic spelling of each project (what a buyer would type),
not a translation. A compound's own `name_ar` column, editable in the admin,
always wins over the list here, so a new launch can be given its Arabic name
without touching this file. Anything with no Arabic name falls back to its
English one rather than to a guess.
"""

import re

BRAND_AR = "ميليفين"

LOCATION_AR = {
    "New Cairo": "القاهرة الجديدة",
    "North Coast": "الساحل الشمالي",
    "West Cairo": "غرب القاهرة",
    "Ain Sokhna": "العين السخنة",
    "New Capital": "العاصمة الإدارية الجديدة",
    "Red Sea": "البحر الأحمر",
    "Alexandria": "الإسكندرية",
    "Ras Sudr": "رأس سدر",
}

AREA_AR = {
    "5th Settlement": "التجمع الخامس",
    "6th Settlement": "التجمع السادس",
    "Mostakbal City": "مدينة المستقبل",
    "New Heliopolis": "هليوبوليس الجديدة",
    "El Shorouk": "الشروق",
    "Zomra East": "زمرة إيست",
    "North Investors": "المستثمرين الشمالية",
    "New Cairo": "القاهرة الجديدة",
    "Citystars Park Street": "سيتي ستارز بارك ستريت",
    "Ras El Hekma": "رأس الحكمة",
    "Al Dabaa": "الضبعة",
    "Sidi Heneish": "سيدي حنيش",
    "Sidi Abdel Rahman": "سيدي عبد الرحمن",
    "Al Alamein": "العلمين",
    "Alam Al Roum": "علم الروم",
    "Marsa Matrouh": "مرسى مطروح",
    "Ghazala Bay": "غزالة باي",
    "El Hamam": "الحمام",
    "October Gardens": "حدائق أكتوبر",
    "6th of October City": "مدينة 6 أكتوبر",
    "El Sheikh Zayed": "الشيخ زايد",
    "New Zayed": "زايد الجديدة",
    "Northern Expansion": "التوسعات الشمالية",
    "R4": "الحي R4",
    "R7": "الحي R7",
    "R8": "الحي R8",
    "Kayan City": "كيان سيتي",
    "Investors Area": "منطقة المستثمرين",
    "New Capital City": "العاصمة الإدارية",
    "Soma Bay": "سوما باي",
    "El Gouna": "الجونة",
    "Sahl Hasheesh": "سهل حشيش",
    "Ain Sokhna": "العين السخنة",
    "Ras Sudr": "رأس سدر",
    "Azha": "أزها",
    "La Vista 6": "لافيستا 6",
    "La Vista Gardens": "لافيستا جاردنز",
    "La Vista Ray": "لافيستا راي",
    "Telal Sokhna": "تلال السخنة",
    "Jebal El Sokhna": "جبال السخنة",
    "Baymount": "باي ماونت",
    "Boho El Sokhna": "بوهو السخنة",
    "The Groove": "ذا جروف",
    "Il Monte Galala": "المونت جلالة",
    "Jura": "جورا",
    "Laguna Bay": "لاجونا باي",
    "Lasirena Palm Beach": "لاسيرينا بالم بيتش",
    "Mini Egypt": "ميني إيجيبت",
    "Murano": "مورانو",
}

DEVELOPER_AR = {
    "Mountain View": "ماونتن فيو",
    "Nations of Sky": "نيشنز أوف سكاي",
    "Hyde Park Developments": "هايد بارك للتطوير",
    "Ora Developers": "أورا للتطوير",
    "IL Cazar Developments": "الكازار للتطوير",
    "Tatweer Misr": "تطوير مصر",
    "Modon Properties": "مدن العقارية",
    "Modon": "مدن",
    "Modon Egypt": "مدن مصر",
    "People & Places": "بيبول آند بليسز",
    "La Vista Developments": "لافيستا للتطوير",
    "Marakez Developments": "مراكز للتطوير",
    "Madaar Development": "مدار للتطوير",
    "Palm Hills Developments": "بالم هيلز للتعمير",
    "The Waterway Developments": "ذا ووتر واي للتطوير",
    "Mabany Edris": "مباني إدريس",
    "PRE Group": "بي آر إي جروب",
    "Hassan Allam Properties": "حسن علام العقارية",
    "Hassan Allam Holding": "حسن علام القابضة",
    "SODIC": "سوديك",
    "Vie Communities": "في كوميونيتيز",
    "LMD": "إل إم دي",
    "Al Qamzi Developments": "القمزي للتطوير",
    "Sky Innovo Developments": "سكاي إنوفو للتطوير",
    "Qatari Diar": "الديار القطرية",
    "Soma Bay": "سوما باي",
    "Orascom Development Egypt": "أوراسكوم للتنمية مصر",
    "The Land Developers (TLD)": "ذا لاند ديفلوبرز",
    "IGI Real Estate": "آي جي آي العقارية",
    "Centrada Developments": "سنترادا للتطوير",
    "BETA Developments": "بيتا للتطوير",
    "One Of One Developments": "وان أوف وان للتطوير",
    "Upwyde Developments": "أب وايد للتطوير",
    "City Edge Developments": "سيتي إيدج للتطوير",
    "Solid Developments": "سوليد للتطوير",
    "Zaya Development": "زايا للتطوير",
    "ADD Properties": "إيه دي دي العقارية",
    "Guira Developments": "جيرا للتطوير",
    "TBK Developments": "تي بي كيه للتطوير",
    "Torec Developments": "توريك للتطوير",
    "Kayan Real Estate": "كيان العقارية",
    "Efid Development": "إيفيد للتطوير",
    "Rock Developments": "روك للتطوير",
    "Dunes Development": "ديونز للتطوير",
    "Palmier Developments": "بالمير للتطوير",
    "MAVEN DEVELOPMENTS": "مافن للتطوير",
    "Atric Developments": "أتريك للتطوير",
    "DM DEVELOPMENT": "دي إم للتطوير",
    "J Communities": "جيه كوميونيتيز",
    "Capital Development": "كابيتال للتطوير",
    "Lasirena Group": "مجموعة لاسيرينا",
    "Wadi Degla Developments": "وادي دجلة للتطوير",
    "Roya Developments": "رؤية للتطوير",
    "Tameer": "تعمير",
    "Dar Al Alamia Developments": "دار العالمية للتطوير",
    "New Plan": "نيو بلان",
    "Menassat Developments": "منصات للتطوير",
    "Al - Borouj Misr Developments Group (ABM)": "البروج مصر للتطوير",
    "Madinet Masr": "مدينة مصر",
    "Redcon for Offices and Commercial Centers": "ريدكون للمكاتب والمراكز التجارية",
    "Housing and Development Properties HDP": "التعمير والإسكان العقارية HDP",
    "Home Town Developments": "هوم تاون للتطوير",
    "Aspect Development": "أسبكت للتطوير",
    "Concrete Development": "كونكريت للتطوير",
    "Al Ahly Sabbour Developments": "الأهلي صبور للتنمية",
    "Mint Al Ahly Sabbour": "مينت الأهلي صبور",
    "Nakheel Developments": "نخيل للتطوير",
    "STM Developments": "إس تي إم للتطوير",
    "Better Home": "بيتر هوم",
    "Mercon Developments": "ميركون للتطوير",
    "Arab Developers Holding": "المطورون العرب القابضة",
    "Cornerstone Development": "كورنرستون للتطوير",
    "Khaled Sabry Holding": "خالد صبري القابضة",
    "Royal Development": "رويال للتطوير",
    "Paragon Adeer": "باراجون أدير",
    "Saudi Egyptian Developers (SED)": "السعودية المصرية للتعمير",
    "Sky AD Developments": "سكاي أبوظبي للتطوير",
    "Nile Developments": "النيل للتطوير",
    "Jadeer Realestate": "جدير العقارية",
    "Empire State Developments": "إمباير ستيت للتطوير",
    "Gates Development": "جيتس للتطوير",
    "Radix Development": "راديكس للتطوير",
    "La Verde Developments": "لافيردي للتطوير",
    "MBG Developments": "إم بي جي للتطوير",
    "UC Developments": "يو سي للتطوير",
    "Misr Italia Properties": "مصر إيطاليا العقارية",
    "Taj Misr Developments": "تاج مصر للتطوير",
    "Sorouh Developments": "صروح للتطوير",
    "Emaar Rezk Group Developments": "إعمار رزق جروب",
    "SERAC Developments": "سيراك للتطوير",
    "Reedy Group": "ريدي جروب",
    "Arabella": "أرابيلا",
    "Beit Al Bahr": "بيت البحر",
    "Melee Development": "ميلي للتطوير",
    "Shehab Mazhar": "شهاب مظهر",
    "Marseilia Real Estate Investment S.A.E": "مارسيليا للاستثمار العقاري",
    "EGYGAB": "إيجي جاب",
    "Naia Developments": "نايا للتطوير",
    "Q Developments": "كيو للتطوير",
    "Arabia Holding": "أرابيا القابضة",
    "Starlight Developments": "ستارلايت للتطوير",
    "Morshedy Group": "مجموعة المرشدي",
    "Akam Developments": "أكام للتطوير",
    "RFCO Development": "آر إف سي أو للتطوير",
    "Dorra Group": "مجموعة درة",
    "Cairo Capital Developments": "كايرو كابيتال للتطوير",
    "One Development": "وان للتطوير",
    "Katameya Group": "مجموعة القطامية",
}

UNIT_TYPE_AR = {
    "apartment": "شقة", "duplex": "دوبلكس", "penthouse": "بنتهاوس",
    "chalet": "شاليه", "villa": "فيلا", "townhouse": "تاون هاوس",
    "town house": "تاون هاوس", "twinhouse": "توين هاوس", "twin house": "توين هاوس",
    "studio": "ستوديو", "loft": "لوفت", "cabin": "كابينة",
    "commercial": "تجاري", "retail": "محل تجاري", "medical": "عيادة",
    "clinic": "عيادة", "administrative": "إداري", "administrative office": "مكتب إداري",
    "office": "مكتب", "standalone villa": "فيلا مستقلة", "serviced apartment": "شقة فندقية",
}
UNIT_TYPE_PLURAL_AR = {
    "شقة": "شقق", "دوبلكس": "دوبلكس", "بنتهاوس": "بنتهاوس", "شاليه": "شاليهات",
    "فيلا": "فيلات", "تاون هاوس": "تاون هاوس", "توين هاوس": "توين هاوس",
    "ستوديو": "ستوديوهات", "لوفت": "لوفت", "كابينة": "كبائن", "تجاري": "وحدات تجارية",
    "محل تجاري": "محلات تجارية", "عيادة": "عيادات", "إداري": "وحدات إدارية",
    "مكتب إداري": "مكاتب إدارية", "مكتب": "مكاتب", "فيلا مستقلة": "فيلات مستقلة",
    "شقة فندقية": "شقق فندقية",
}
COMMERCIAL_TYPES = {"تجاري", "محل تجاري", "عيادة", "إداري", "مكتب إداري", "مكتب"}

COMPOUND_AR = {
    "creekview": "كريك فيو", "creekview-2": "كريك فيو",
    "perla-north-coast": "بيرلا الساحل الشمالي",
    "seashore-hyde-park-north": "سي شور هايد بارك نورث",
    "silversands-north-coast": "سيلفر ساندس الساحل الشمالي",
    "safia-ras-el-hekma": "صافية رأس الحكمة",
    "salt-north-coast": "سولت الساحل الشمالي",
    "ras-el-hekma-egypt-modon": "رأس الحكمة مدن",
    "the-med-north-coast": "ذا ميد الساحل الشمالي",
    "hyde-park-central": "هايد بارك سنترال",
    "patio-vida": "باتيو فيدا", "el-patio-jade": "الباتيو جايد", "el-patio-riva": "الباتيو ريفا",
    "zed-east": "زيد إيست", "crescent-walk": "كريسنت ووك", "azha": "أزها السخنة",
    "la-vista-6": "لافيستا 6", "la-vista-gardens": "لافيستا جاردنز",
    "palmet-new-cairo": "بالميت القاهرة الجديدة", "palm-hills-alexandria": "بالم هيلز الإسكندرية",
    "badya": "بادية", "hacienda-west": "هاسيندا ويست", "palmet-6-october": "بالميت أكتوبر",
    "village-de-la-capitale": "فيلدج دي لا كابيتال",
    "jirian-palm-hills": "جريان بالم هيلز", "97-hills": "97 هيلز",
    "hacienda-waters": "هاسيندا ووترز", "hacienda-blue": "هاسيندا بلو",
    "hacienda-ras-el-hekma": "هاسيندا رأس الحكمة", "hacienda-bay": "هاسيندا باي",
    "palm-parks": "بالم باركس", "palm-hills-new-cairo": "بالم هيلز القاهرة الجديدة",
    "zed": "زيد الشيخ زايد", "solana": "سولانا", "solana-east": "سولانا إيست",
    "azha-north-coast": "أزها الساحل الشمالي", "the-hillage": "ذا هيلدج",
    "the-waterway-new-cairo": "ذا ووتر واي القاهرة الجديدة",
    "the-waterway-north-coast": "ذا ووتر واي الساحل الشمالي",
    "the-view-waterway": "ذا فيو ووتر واي", "w-signature": "دبليو سيجنتشر",
    "triangle": "تراينجل", "w55": "W55", "koun": "كون", "ons": "أُنس",
    "telal-north-coast": "تلال الساحل الشمالي", "telal-sokhna": "تلال السخنة",
    "stone-residence": "ستون ريزيدنس", "jebal-el-sokhna": "جبال السخنة",
    "hadaba": "هضبة أكتوبر", "stone-park": "ستون بارك", "the-brooks": "ذا بروكس",
    "telal-east": "تلال إيست", "ivoire-west": "إيفوار ويست", "ivoire-east": "إيفوار إيست",
    "point-90-mall": "بوينت 90 مول", "swanlake-residences": "سوان ليك ريزيدنس",
    "swan-lake-west": "سوان ليك ويست", "park-central-terraces": "بارك سنترال تراسيز",
    "the-great-lawn-park-central": "ذا جريت لون بارك سنترال", "the-valleys": "ذا فاليز",
    "ogami-ras-el-hekma": "أوجامي رأس الحكمة", "east-vale": "إيست فيل",
    "sodic-east": "سوديك إيست", "westown-medical-center": "ويستاون ميديكال سنتر",
    "the-estates-residence": "ذي إستيتس ريزيدنس", "westown-the-portal": "ويستاون ذا بورتال",
    "june": "جون سوديك", "karmell-new-zayed": "كارمل زايد الجديدة", "vye-sodic": "فاي سوديك",
    "the-estates": "ذي إستيتس", "vie-halo": "في هالو",
    "aliva-mountain-view-mostakbal-city": "أليفا ماونتن فيو مدينة المستقبل",
    "crysta": "كريستا", "grand-valleys-kayan-city": "جراند فاليز كيان سيتي",
    "jirian-mountain-view": "جريان ماونتن فيو", "kings-way": "كينجز واي",
    "aria": "آريا", "being": "بيينج", "one-ninety": "وان ناينتي", "stei8ht": "ستيت",
    "three-sixty": "ثري سيكستي", "zoya-ghazala-bay": "زويا غزالة باي",
    "lvls-mountain-view": "ليفلز ماونتن فيو", "mountain-view-1-1": "ماونتن فيو 1.1",
    "mountain-view-3": "ماونتن فيو 3", "mountain-view-4": "ماونتن فيو 4",
    "mountain-view-chillout-park": "ماونتن فيو تشيل أوت بارك",
    "mountain-view-executive-residence-katameya": "ماونتن فيو إكزيكيوتيف ريزيدنس القطامية",
    "mountain-view-hyde-park": "ماونتن فيو هايد بارك",
    "mountain-view-icity-new-cairo": "ماونتن فيو آي سيتي القاهرة الجديدة",
    "mountain-view-icity-october": "ماونتن فيو آي سيتي أكتوبر",
    "mountain-view-ras-el-hekma": "ماونتن فيو رأس الحكمة",
    "mountain-view-sokhna": "ماونتن فيو السخنة", "plage": "بلاج",
    "cityzen": "سيتي زن", "cityzen-2": "سيتي زن", "eastshire": "إيست شاير",
    "seazen": "سي زن", "park-st-edition": "بارك ستريت إديشن",
    "citystars-park-street": "سيتي ستارز بارك ستريت", "alam-al-roum": "علم الروم",
    "arc-soma-bay": "آرك سوما باي", "blanca-gardens": "بلانكا جاردنز",
    "blanca-gardens-2": "بلانكا جاردنز 2", "blanca-gardens-collection": "بلانكا جاردنز كولكشن",
    "coral-coves": "كورال كوفز", "fanadir-shores": "فنادير شورز",
    "greens-baywest-valley": "جرينز باي ويست فالي", "il-bayou": "إل بايو",
    "kamaran": "كمران الجونة", "north-bay-el-gouna": "نورث باي الجونة", "nuba": "نوبة الجونة",
    "shedwan-in-el-gouna": "شدوان الجونة", "siba-el-gouna": "سيبا الجونة",
    "the-nines-el-gouna": "ذا ناينز الجونة", "tuban-el-gouna": "طوبان الجونة",
    "wadi-soma": "وادي سوما", "ashgar-city": "أشجار سيتي", "believe": "بيليف",
    "beta-residence": "بيتا ريزيدنس", "bridges-in-el-sheikh-zayed": "بريدجز الشيخ زايد",
    "c9": "C9", "centrada-one": "سنترادا وان", "centrada-rise": "سنترادا رايز",
    "commonhaus": "كومن هاوس", "etapa-square": "إيتابا سكوير", "golf-central": "جولف سنترال",
    "hom-october-gardens": "هوم حدائق أكتوبر",
    "hyatt-centric-in-el-sheikh-zayed": "حياة سنتريك الشيخ زايد",
    "jirian-nations-of-sky": "جريان نيشنز أوف سكاي", "kaia": "كايا",
    "key-of-greens": "كي أوف جرينز", "kite-in-october-gardens": "كايت حدائق أكتوبر",
    "mall-t-square": "تي سكوير مول", "nasa-mall": "ناسا مول", "nine08": "ناين 08",
    "park-valley-lake": "بارك فالي ليك", "park-valley-zayed-13": "بارك فالي زايد 13",
    "rock-eden": "روك إيدن", "t-pearl": "تي بيرل", "the-crown-extension": "ذا كراون إكستنشن",
    "the-flow": "ذا فلو", "v-residence": "في ريزيدنس", "vert": "فيرت", "westrict": "ويستركت",
    "zayard-elite": "زايارد إيليت", "zayard-memora": "زايارد ميمورا",
    "zayard-north-strike": "زايارد نورث سترايك", "zayard-villa": "زايارد فيلا",
    "baymount": "باي ماونت السخنة", "boho-el-sokhna": "بوهو السخنة",
    "brellia-the-groove": "بريليا ذا جروف", "elva-il-monte-galala": "إلفا المونت جلالة",
    "jebal-el-sokhna-aqua-zone": "جبال السخنة أكوا زون",
    "jebal-el-sokhna-sea-walk": "جبال السخنة سي ووك", "jura-phase-2": "جورا المرحلة الثانية",
    "la-vista-6-phase-1": "لافيستا 6 المرحلة الأولى", "la-vista-6-phase-2": "لافيستا 6 المرحلة الثانية",
    "la-vista-ray": "لافيستا راي", "lacerta": "لاسيرتا", "laguna-bay": "لاجونا باي",
    "lasirena-palm-beach": "لاسيرينا بالم بيتش",
    "maesta-towers-il-mont-glala": "مايستا تاورز المونت جلالة",
    "marina-towers-il-monte-galala": "مارينا تاورز المونت جلالة", "mini-egypt": "ميني إيجيبت",
    "ojo-murano": "أوجو مورانو", "phia-il-monte-galala": "فيا المونت جلالة",
    "riva-the-groove": "ريفا ذا جروف", "sereia-the-groove": "سيريا ذا جروف",
    "tamera": "تاميرا", "telal-shores": "تلال شورز",
    "maesta-il-monte-galala": "مايستا المونت جلالة", "m-residence": "إم ريزيدنس",
    "27-residence": "27 ريزيدنس", "acasa-alma": "أكاسا ألما", "amara": "أمارا",
    "begonia-residence": "بيجونيا ريزيدنس", "beta-greens": "بيتا جرينز",
    "the-red-residence": "ذا ريد ريزيدنس",
    "central-residence-hyde-park-central": "سنترال ريزيدنس هايد بارك سنترال",
    "club-views-sarai": "كلوب فيوز سراي",
    "clubside-apartments-district-5": "كلوب سايد ديستريكت 5",
    "d-parks-new-cairo": "دي باركس القاهرة الجديدة", "el-patio-5-east": "الباتيو 5 إيست",
    "el-patio-casa": "الباتيو كازا", "el-patio-hills": "الباتيو هيلز",
    "el-patio-oro-phase-1": "الباتيو أورو المرحلة الأولى",
    "el-patio-oro-phase-3": "الباتيو أورو المرحلة الثالثة",
    "el-patio-oro-phase-4": "الباتيو أورو المرحلة الرابعة",
    "el-patio-prime": "الباتيو برايم", "el-patio-sola": "الباتيو سولا",
    "el-patio-town": "الباتيو تاون", "esse-residence": "إيسي ريزيدنس",
    "g-haus-glen": "جي هاوس جلين", "golden-gate": "جولدن جيت", "golf-town": "جولف تاون",
    "grand-lane": "جراند لين", "grounds": "جراوندز", "grova-east-hills": "جروفا إيست هيلز",
    "home-residence": "هوم ريزيدنس", "jade-blue": "جايد آند بلو", "jiwar": "جوار",
    "l-avenir": "لافينير", "livyn": "ليفين", "mayan": "مايان",
    "mayan-el-shorouk": "مايان الشروق", "midtown-new-cairo": "ميدتاون القاهرة الجديدة",
    "neo-lakes": "نيو ليكس", "ninety-avenue": "ناينتي أفينيو", "nurai": "نوراي",
    "nyoum-mostaqbal-city": "نيوم مدينة المستقبل", "prk-vie": "بارك في", "red": "ريد",
    "rock-green": "روك جرين", "rock-white": "روك وايت", "roofscape-at-east": "روف سكيب آت إيست",
    "rosail-in-mostakbal-city": "روزيل مدينة المستقبل", "najm-in-6th-settlement": "نجم التجمع السادس",
    "scenes-in-mostakbal-city": "سينز مدينة المستقبل",
    "east-vale-in-mostakbal-city": "إيست فيل مدينة المستقبل", "sumou-boulevard": "سمو بوليفارد",
    "talala": "تلالا", "the-butterfly": "ذا باترفلاي",
    "the-lakes-villas-bloomfields": "ذا ليكس فيلاز بلومفيلدز",
    "the-phoenix-swanlake-residences": "ذا فينيكس سوان ليك ريزيدنس",
    "the-valleys-phase-3": "ذا فاليز المرحلة الثالثة", "the-waterway-villas": "ذا ووتر واي فيلاز",
    "tierra": "تييرا", "vea": "فيا", "v40": "V40", "vallis": "فاليس",
    "vie-collective": "في كوليكتيف", "wbr1": "WBR1", "river-district": "ريفر ديستريكت",
    "chapters-residence-r8": "تشابترز ريزيدنس R8", "upmount": "أب ماونت",
    "la-vista-city": "لافيستا سيتي", "canyon8": "كانيون 8", "40-square": "40 سكوير",
    "lagoons-new-capital": "لاجونز العاصمة الإدارية",
    "catalan-in-new-capital-city": "كتالان العاصمة الإدارية", "ray-residence": "راي ريزيدنس",
    "la-verde-new-capital": "لافيردي العاصمة الإدارية", "diplo-east": "ديبلو إيست",
    "suli-golf-residence": "سولي جولف ريزيدنس", "the-creeks-villas": "ذا كريكس فيلاز",
    "midtown-new-capital-villa": "ميدتاون فيلا العاصمة الإدارية", "midtown-solo": "ميدتاون سولو",
    "de-joya-4": "دي جويا 4", "rosevil": "روزفيل", "la-verde-casette": "لافيردي كازيت",
    "ri8": "Ri8", "talah-in-new-capital-city": "تالا العاصمة الإدارية", "bleu-vert": "بلو فيرت",
    "nobu-residence": "نوبو ريزيدنس", "salt-marina": "سولت مارينا", "sea-veil": "سي فيل",
    "alura": "ألورا", "aquamarine-june": "أكوامارين جون", "beach-front-towers": "بيتش فرونت تاورز",
    "beyond-blue": "بيوند بلو", "blu-stays-the-island": "بلو ستايز ذا آيلاند",
    "blue-island-crysta": "بلو آيلاند كريستا", "caesar-extension-1": "سيزر إكستنشن 1",
    "caesar-extension-2": "سيزر إكستنشن 2", "ciano-lagoon": "تشيانو لاجون", "cielo": "سيلو",
    "club-hill-solare": "كلوب هيل سولاري", "d-bay": "دي باي",
    "direction-white-oyster": "دايركشن وايت أويستر",
    "direction-white-phase-one": "دايركشن وايت المرحلة الأولى",
    "downtown-extension-in-al-alamein": "داون تاون العلمين الامتداد",
    "elea-azha-north": "إيليا أزها نورث", "evia-mountain-view": "إيفيا ماونتن فيو",
    "hills-beit-al-bahr": "هيلز بيت البحر", "il-latini-city-edge": "الحي اللاتيني سيتي إيدج",
    "il-latini-sed": "الحي اللاتيني السعودية المصرية", "kin-island-crysta": "كين آيلاند كريستا",
    "kynd-cabanas": "كايند كابانز", "la-vista-cascada": "لافيستا كاسكادا",
    "la-vista-ras-el-hekma": "لافيستا رأس الحكمة",
    "lagoona-la-vista-ras-el-hekma": "لاجونا لافيستا رأس الحكمة",
    "lagoons-al-alamin": "لاجونز العلمين", "lasirena-north-coast": "لاسيرينا الساحل الشمالي",
    "lunas": "لوناس", "marsa-baghush": "مرسى باغوش", "marseilia-beach-4": "مارسيليا بيتش 4",
    "masaya-in-sidi-abdel-rahman": "مسايا سيدي عبد الرحمن", "mazeej": "مزيج",
    "naia-bay-phase-1": "نايا باي المرحلة الأولى", "naia-bay-phase-2": "نايا باي المرحلة الثانية",
    "olive-oasis-solare": "أوليف أواسيس سولاري",
    "ophelia-azha-ras-el-hekma": "أوفيليا أزها رأس الحكمة", "pearl-june": "بيرل جون",
    "q-bay": "كيو باي", "q-north": "كيو نورث", "r3-oasis": "R3 أواسيس",
    "r4-the-grove": "R4 ذا جروف", "r8-breeze": "R8 بريز", "rivette-amwaj": "ريفيت أمواج",
    "ruby-in-el-hamam": "روبي الحمام", "sachi": "ساتشي", "sadaf": "صدف", "seavia": "سيفيا",
    "seazen-phase-1": "سي زن المرحلة الأولى", "see-the-sea": "سي ذا سي",
    "shore-residence": "شور ريزيدنس", "shores-beit-al-bahr": "شورز بيت البحر",
    "surf-and-sand-seazen": "سيرف آند ساند سي زن",
    "swissotel-residences-naia-bay": "سويس أوتيل ريزيدنس نايا باي", "telal-soul": "تلال سول",
    "the-beach-top-lvls": "ذا بيتش توب ليفلز",
    "the-boardwalk-condos-cali-coast": "ذا بورد ووك كالي كوست",
    "the-cove-silversands": "ذا كوف سيلفر ساندس",
    "the-gray-laguna-the-boulevard": "ذا جراي لاجونا ذا بوليفارد",
    "the-island-marina-5": "ذا آيلاند مارينا 5", "the-island-zahra": "ذا آيلاند زهرة",
    "the-lighthouse-village": "ذا لايت هاوس فيلدج",
    "the-waterway-north-coast-phase-two": "ذا ووتر واي الساحل الشمالي المرحلة الثانية",
    "town-island": "تاون آيلاند", "vela-azha-ras-el-hekma": "فيلا أزها رأس الحكمة",
    "velais-in-ras-el-hekma": "فيليه رأس الحكمة", "wadi-west-ras-el-hekma": "وادي ويست رأس الحكمة",
    "water-creek-direction-white": "ووتر كريك دايركشن وايت",
    "water-crest-direction-white": "ووتر كريست دايركشن وايت",
    "waterside-seashore": "ووتر سايد سي شور",
    "yemm-beach-plaza-ras-el-hekma": "يَم بيتش بلازا رأس الحكمة",
    "yemm-boulevard-ras-el-hekma": "يَم بوليفارد رأس الحكمة", "youd": "يود",
    "zahra-morshedy-group": "زهرة المرشدي", "villagio-gray": "فيلاجيو جراي",
    "collage-ivoire-east": "كولاج إيفوار إيست", "el-patio-town-side": "الباتيو تاون سايد",
    "mountain-view-1-1-phase-2": "ماونتن فيو 1.1 المرحلة الثانية",
    "taj-city-new-phase": "تاج سيتي المرحلة الجديدة", "yemm-views": "يَم فيوز",
    "marina-waterfront-residences": "مارينا ووتر فرونت ريزيدنس", "indigo": "إنديجو",
    "rock-capital-ii": "روك كابيتال 2", "ainava": "أينافا", "windora": "ويندورا",
    "kazumi": "كازومي", "il-mondo": "إل موندو", "ranches": "رانشز",
    "t-lake-west": "تي ليك ويست", "the-village-views": "ذا فيلدج فيوز", "do": "دو",
    "lush-valley": "لاش فالي", "katameya-40": "قطامية 40", "u-nurai": "يو نوراي",
    "levora-tower": "ليفورا تاور", "collage-seasons": "كولاج سيزونز",
    "yemm-links-villas": "يَم لينكس فيلاز", "the-lakes-sodic-east": "ذا ليكس سوديك إيست",
}

_COMMERCIAL_NAME = re.compile(
    r"\b(mall|tower|towers|medical|plaza|square|business|portal|offices?|clinic)\b", re.I)


def has_arabic(text):
    return bool(re.search(r"[؀-ۿ]", text or ""))


def name_ar(compound):
    """The Arabic name: the row's own, else the list above, else nothing."""
    own = (getattr(compound, "name_ar", None) or "").strip()
    return own or COMPOUND_AR.get(compound.slug, "")


def display_name(compound):
    return name_ar(compound) or (compound.name or "").strip()


def developer_ar(name):
    name = (name or "").strip()
    return DEVELOPER_AR.get(name, name)


def area_ar(name):
    name = (name or "").strip()
    return AREA_AR.get(name) or LOCATION_AR.get(name) or name


def location_ar(name):
    name = (name or "").strip()
    return LOCATION_AR.get(name) or AREA_AR.get(name) or name


def place_ar(compound):
    """'رأس الحكمة، الساحل الشمالي' -- area then region, without repeating."""
    parts = []
    for value in (area_ar(compound.area), location_ar(compound.location)):
        if value and value not in parts:
            parts.append(value)
    return "، ".join(parts)


def unit_type_ar(unit_type):
    raw = (unit_type or "").strip()
    return UNIT_TYPE_AR.get(raw.lower(), raw)


def unit_types_ar(compound, plural=True):
    """Distinct unit types on offer, in the order they first appear."""
    seen = []
    for unit in compound.units:
        word = unit_type_ar(unit.unit_type)
        if plural:
            word = UNIT_TYPE_PLURAL_AR.get(word, word)
        if word and word not in seen:
            seen.append(word)
    return seen


def kind_ar(compound):
    """'كمبوند' for somewhere to live, 'مشروع' for malls, offices and clinics."""
    types = {unit_type_ar(u.unit_type) for u in compound.units if (u.unit_type or "").strip()}
    if types and types <= COMMERCIAL_TYPES:
        return "مشروع"
    if not types and _COMMERCIAL_NAME.search(compound.name or ""):
        return "مشروع"
    return "كمبوند"


def money_ar(value, currency="EGP"):
    """12500000 -> '12.5 مليون جنيه'; under a million is written in full."""
    if value is None:
        return ""
    number = float(value)
    unit = {"EGP": "جنيه", "USD": "دولار", "EUR": "يورو"}.get((currency or "EGP").upper(), currency or "")
    if number >= 1_000_000:
        millions = number / 1_000_000
        text = f"{millions:.2f}".rstrip("0").rstrip(".")
        return f"{text} مليون {unit}".strip()
    return f"{number:,.0f} {unit}".strip()


def full_money_ar(value, currency="EGP"):
    if value is None:
        return ""
    unit = {"EGP": "جنيه", "USD": "دولار", "EUR": "يورو"}.get((currency or "EGP").upper(), currency or "")
    return f"{float(value):,.0f} {unit}".strip()


_FREQUENCY_AR = [
    (re.compile(r"semi[\s-]?annual", re.I), "نصف سنوي"),
    (re.compile(r"quarter", re.I), "ربع سنوي"),
    (re.compile(r"month", re.I), "شهري"),
    (re.compile(r"annual|yearly", re.I), "سنوي"),
]
_YEARS = re.compile(r"(\d+(?:\.\d+)?)\s*(?:years?|yrs?)", re.I)
_DOWN = re.compile(r"(\d+(?:\.\d+)?)\s*%\s*(?:down\s*payment|dp|downpayment)", re.I)
_DOWN_AFTER = re.compile(r"(?:down\s*payment|dp)\s*(?:of\s*)?(\d+(?:\.\d+)?)\s*%", re.I)
_AMOUNT = re.compile(r"(?<![\d.%])(\d{1,3}(?:,\d{3})+|\d{4,})(?!\s*%)")


def plan_parts(text):
    """What can be read out of a payment-plan line: down payment %, years,
    frequency and instalment amount. Missing parts are None."""
    raw = (text or "").strip()
    down = _DOWN.search(raw) or _DOWN_AFTER.search(raw)
    years = _YEARS.search(raw)
    frequency = next((word for pattern, word in _FREQUENCY_AR if pattern.search(raw)), None)
    amount = _AMOUNT.search(raw)
    return {
        "down": float(down.group(1)) if down else None,
        "years": float(years.group(1)) if years else None,
        "frequency": frequency,
        "amount": float(amount.group(1).replace(",", "")) if amount else None,
    }


def _num(value):
    return f"{value:g}"


def years_ar(value):
    count = _num(value)
    if value == 1:
        return "سنة واحدة"
    if value == 2:
        return "سنتين"
    return f"{count} سنوات" if 3 <= value <= 10 else f"{count} سنة"


def payment_plan_ar(text):
    """'161,303 quarterly / 10 Years' -> 'قسط 161,303 جنيه ربع سنوي على 10 سنوات'.

    A line nothing can be read from is returned as it is: showing the
    original is better than showing an Arabic sentence that says less.
    """
    raw = (text or "").strip()
    if not raw:
        return ""
    parts = plan_parts(raw)
    bits = []
    if parts["down"] is not None:
        bits.append(f"مقدم {_num(parts['down'])}%")
    instalment = ""
    if parts["amount"] is not None and (parts["frequency"] or parts["years"]):
        instalment = f"قسط {parts['amount']:,.0f} جنيه"
        if parts["frequency"]:
            instalment += f" {parts['frequency']}"
    elif parts["frequency"]:
        instalment = f"تقسيط {parts['frequency']}"
    if parts["years"] is not None:
        instalment = (instalment or "تقسيط") + f" على {years_ar(parts['years'])}"
    if instalment:
        bits.append(instalment)
    return "، ".join(bits) if bits else raw


def plan_summary_ar(compound):
    """One line for the whole compound: the lowest down payment and the longest
    instalment period across its units. '' when no unit states either."""
    downs, years = [], []
    for unit in compound.units:
        parts = plan_parts(unit.payment_plan)
        if parts["down"] is not None:
            downs.append(parts["down"])
        if parts["years"] is not None:
            years.append(parts["years"])
    bits = []
    if downs:
        bits.append(f"مقدم يبدأ من {_num(min(downs))}%")
    if years:
        bits.append(f"تقسيط حتى {years_ar(max(years))}")
    return " و".join(bits)


def intro_ar(compound):
    """The opening paragraph, written from the facts the row actually has."""
    kind = kind_ar(compound)
    name = display_name(compound)
    english = (compound.name or "").strip()
    developer = developer_ar(compound.developer)
    place = place_ar(compound)
    sentence = f"{kind} {name}"
    if english and english != name:
        sentence += f" ({english})"
    if developer:
        sentence += f" من تطوير {developer}"
    if place:
        sentence += f"، ويقع في {place}"
    sentences = [sentence + "."]

    types = unit_types_ar(compound)
    if types:
        sentences.append("يضم المشروع " + "، ".join(types[:6]) + ".")
    if compound.min_price is not None:
        price = f"تبدأ الأسعار من {money_ar(compound.min_price, compound.currency)}"
        if compound.max_price is not None and compound.max_price != compound.min_price:
            price += f" وتصل إلى {money_ar(compound.max_price, compound.currency)}"
        sentences.append(price + ".")
    plan = plan_summary_ar(compound)
    if plan:
        sentences.append("أنظمة السداد: " + plan + ".")
    if compound.delivery_year:
        sentences.append(f"الاستلام المتوقع {compound.delivery_year}.")
    return " ".join(sentences)


def faq_ar(compound):
    """Question-and-answer pairs for the page and its FAQ markup. Only
    questions the row can answer are asked."""
    kind = kind_ar(compound)
    name = display_name(compound)
    developer = developer_ar(compound.developer)
    place = place_ar(compound)
    items = []
    if compound.min_price is not None:
        answer = f"تبدأ أسعار {kind} {name} من {full_money_ar(compound.min_price, compound.currency)}"
        if compound.max_price is not None and compound.max_price != compound.min_price:
            answer += f" وتصل إلى {full_money_ar(compound.max_price, compound.currency)}"
        items.append((f"ما هي أسعار {kind} {name}؟", answer + "، حسب نوع الوحدة ومساحتها."))
    else:
        items.append((f"ما هي أسعار {kind} {name}؟",
                      f"الأسعار متاحة عند الطلب. تواصل مع {BRAND_AR} للحصول على أحدث الأسعار وأنظمة السداد."))
    if place:
        items.append((f"أين يقع {kind} {name}؟", f"يقع {kind} {name} في {place}."))
    if developer:
        items.append((f"من هو مطور {kind} {name}؟", f"المشروع من تطوير {developer}."))
    plan = plan_summary_ar(compound)
    if plan:
        items.append((f"ما هي أنظمة السداد في {kind} {name}؟",
                      f"الأنظمة المتاحة حاليًا: {plan}. تختلف الخطة حسب الوحدة والمرحلة."))
    types = unit_types_ar(compound)
    if types:
        items.append((f"ما هي أنواع الوحدات المتاحة في {kind} {name}؟",
                      "المتاح حاليًا: " + "، ".join(types) + "."))
    if compound.delivery_year:
        items.append((f"متى موعد الاستلام في {kind} {name}؟",
                      f"الاستلام المتوقع في {compound.delivery_year}."))
    return items


# ---------------------------------------------------------------------------
# Area, developer and home pages
# ---------------------------------------------------------------------------

def count_ar(number, one="مشروع", two="مشروعين", few="مشروعات"):
    """Arabic counts change the noun: 1 مشروع، 2 مشروعين، 3-10 مشروعات، 11+ مشروع."""
    if number == 1:
        return f"{one} واحد"
    if number == 2:
        return two
    if 3 <= number <= 10:
        return f"{number} {few}"
    return f"{number} {one}"


def _cheapest(compounds):
    priced = [c for c in compounds if c.min_price is not None]
    return min(priced, key=lambda c: c.min_price) if priced else None


def _distinct(values):
    seen = []
    for value in values:
        if value and value not in seen:
            seen.append(value)
    return seen


def group_types_ar(compounds):
    types = []
    for c in compounds:
        for word in unit_types_ar(c):
            if word not in types:
                types.append(word)
    return types


def place_intro_ar(title, compounds, parent=""):
    """Opening paragraph for an area page, from the compounds actually in it."""
    sentences = [f"يضم {BRAND_AR} {count_ar(len(compounds))} في {title}"
                 + (f"، {parent}" if parent and parent != title else "") + " من المطورين مباشرة."]
    cheapest = _cheapest(compounds)
    if cheapest is not None:
        sentences.append(
            f"تبدأ الأسعار من {money_ar(cheapest.min_price, cheapest.currency)} في {display_name(cheapest)}.")
    developers = _distinct(developer_ar(c.developer) for c in compounds)
    if developers:
        sentences.append("من أبرز المطورين: " + "، ".join(developers[:5]) + ".")
    types = group_types_ar(compounds)
    if types:
        sentences.append("الوحدات المتاحة: " + "، ".join(types[:6]) + ".")
    return " ".join(sentences)


def place_faq_ar(title, compounds):
    items = []
    cheapest = _cheapest(compounds)
    if cheapest is not None:
        items.append((f"ما هي أسعار الكمبوندات في {title}؟",
                      f"تبدأ الأسعار في {title} من {full_money_ar(cheapest.min_price, cheapest.currency)} "
                      f"في {display_name(cheapest)}، وتختلف حسب المشروع ونوع الوحدة والمساحة."))
    names = [display_name(c) for c in compounds]
    if names:
        items.append((f"ما هي أهم الكمبوندات في {title}؟",
                      "من المشروعات المتاحة: " + "، ".join(names[:8])
                      + (" وغيرها." if len(names) > 8 else ".")))
    developers = _distinct(developer_ar(c.developer) for c in compounds)
    if developers:
        items.append((f"من هم أهم المطورين في {title}؟",
                      "، ".join(developers[:8]) + (" وغيرهم." if len(developers) > 8 else ".")))
    plans = [plan_parts(u.payment_plan) for c in compounds for u in c.units]
    downs = [p["down"] for p in plans if p["down"] is not None]
    years = [p["years"] for p in plans if p["years"] is not None]
    if downs or years:
        bits = []
        if downs:
            bits.append(f"مقدم يبدأ من {_num(min(downs))}%")
        if years:
            bits.append(f"تقسيط حتى {years_ar(max(years))}")
        items.append((f"ما هي أنظمة السداد المتاحة في {title}؟",
                      " و".join(bits) + "، حسب المشروع والمطور."))
    return items


def developer_intro_ar(developer, compounds):
    sentences = [f"{developer} لديها {count_ar(len(compounds))} على {BRAND_AR}."]
    places = _distinct(location_ar(c.location) for c in compounds)
    if places:
        sentences.append("تتوزع المشروعات على: " + "، ".join(places[:6]) + ".")
    cheapest = _cheapest(compounds)
    if cheapest is not None:
        sentences.append(
            f"تبدأ الأسعار من {money_ar(cheapest.min_price, cheapest.currency)} في {display_name(cheapest)}.")
    types = group_types_ar(compounds)
    if types:
        sentences.append("الوحدات المتاحة: " + "، ".join(types[:6]) + ".")
    return " ".join(sentences)


def developer_faq_ar(developer, compounds):
    items = []
    names = [display_name(c) for c in compounds]
    if names:
        items.append((f"ما هي مشروعات {developer}؟",
                      "، ".join(names[:10]) + (" وغيرها." if len(names) > 10 else ".")))
    cheapest = _cheapest(compounds)
    if cheapest is not None:
        items.append((f"ما هي أسعار مشروعات {developer}؟",
                      f"تبدأ من {full_money_ar(cheapest.min_price, cheapest.currency)} في {display_name(cheapest)}."))
    places = _distinct(place_ar(c) for c in compounds)
    if places:
        items.append((f"أين تقع مشروعات {developer}؟", "؛ ".join(places[:6]) + "."))
    return items


def faq_markup(items):
    """schema.org FAQPage for a list of (question, answer) pairs."""
    return {
        "@context": "https://schema.org",
        "@type": "FAQPage",
        "inLanguage": "ar",
        "mainEntity": [
            {"@type": "Question", "name": question,
             "acceptedAnswer": {"@type": "Answer", "text": answer}}
            for question, answer in items
        ],
    }


# ---------------------------------------------------------------------------
# The home page in Arabic
# ---------------------------------------------------------------------------
# /ar is the same template as the English home (index.html), section for
# section, calculator included. Every piece of visible text in that template
# goes through HomeText.t(); the English page gets the text back unchanged,
# the Arabic page gets the entry from HOME_AR.

HOME_AR = {
    "Meleven Consultancy — Real Estate Experts in Egypt":
        "ميليفين للاستشارات العقارية - أسعار الكمبوندات في مصر",
    "Curating Egypt's Finest Real Estate": "نختار لك أفضل عقارات مصر",
    "Exclusive Opportunities, Trusted Advice.": "فرص مميزة، ونصيحة تثق فيها.",
    "Exceptional Investments.": "استثمار في مكانه.",
    "Explore Projects →": "تصفح المشروعات ←",
    "Book Consultation": "احجز استشارة",
    "Location": "المنطقة", "All areas": "كل المناطق",
    "Developer": "المطور", "All developers": "كل المطورين",
    "Compound": "الكمبوند", "Search by name": "ابحث بالاسم",
    "Budget (EGP)": "الميزانية (جنيه)", "Min": "من", "Max": "إلى",
    "Search": "بحث",
    "or search in your own words": "أو اكتب اللي بتدور عليه بكلامك",
    "Couldn't process that search — try rephrasing, or use the filters above.":
        "مقدرناش نفهم البحث ده. جرّب تكتبه بطريقة تانية أو استخدم الفلاتر اللي فوق.",
    "Projects": "مشروع", "Project": "مشروع", "Developers": "مطور", "Happy Clients": "عميل سعيد",
    "Plan Your Investment": "خطط لاستثمارك",
    "Find Properties Within Your Budget": "اعرف تشتري إيه بميزانيتك",
    "How much down payment do you have?": "معاك مقدم كام؟",
    "Installment I can afford": "القسط اللي تقدر تدفعه",
    "Frequency": "نظام القسط", "Monthly": "شهري", "Quarterly": "ربع سنوي",
    "Installment Duration": "مدة التقسيط",
    "Area": "المنطقة", "Any area": "أي منطقة",
    "Property Type": "نوع الوحدة", "Any type": "أي نوع",
    "Delivery": "الاستلام", "Any year": "أي سنة",
    "Your Match": "المتاح ليك",
    "Units": "وحدة", "Starting from": "تبدأ من", "EGP": "جنيه",
    "Installments from EGP": "أقساط تبدأ من", "month": "شهريًا", "quarter": "كل 3 شهور",
    "Covered by your down payment": "المقدم بتاعك يغطيها",
    "Matching Properties": "وحدات مناسبة ليك",
    "Unit": "وحدة", "Bed": "غرف", "Bath": "حمام", "On request": "عند الطلب",
    "See My Matches": "شوف كل الوحدات المناسبة",
    "Estimate based on your own down payment, installment and duration — actual payment plans vary by developer.":
        "تقدير مبني على المقدم والقسط والمدة اللي اخترتهم، وأنظمة السداد الفعلية بتختلف من مطور للتاني.",
    "Areas within your budget: ": "مناطق في حدود ميزانيتك: ",
    "Just Announced": "أُعلن عنها حديثًا", "New Launches": "أحدث المشروعات",
    "View all launches →": "كل المشروعات الجديدة ←",
    "Previous launches": "السابق", "Next launches": "التالي",
    "New Launch": "مشروع جديد", "Starting": "تبدأ من", "Price on request": "السعر عند الطلب",
    "Explore Project": "تفاصيل المشروع",
    "Seaside living redefined. Where luxury meets nature.": "حياة على البحر بمعنى جديد.",
    "Top Areas": "أهم المناطق", "View all areas": "كل المناطق",
    "Featured Projects": "مشروعات مميزة", "Handpicked Premium Projects": "مشروعات اخترناها لك",
    "View All Projects": "كل المشروعات", "From": "من",
    "Previous": "السابق", "Next": "التالي", "Save": "حفظ", "Compare": "مقارنة",
    "Partnering With Industry Leaders": "شركاؤنا من كبار المطورين",
    "Why Meleven?": "ليه ميليفين؟", "More Than a Property Portal": "أكتر من مجرد موقع عقارات",
    "Curated Properties": "مشروعات مختارة",
    "Only the finest projects from Egypt's most trusted developers.":
        "أفضل المشروعات فقط، من أكتر المطورين ثقة في مصر.",
    "Investment Focused": "تركيز على الاستثمار",
    "Expert advice to help you make smart, profitable decisions.":
        "نصيحة خبراء تساعدك تاخد قرار صح ومربح.",
    "Global Standards": "معايير عالمية",
    "International-level service backed by local market expertise.":
        "خدمة بمستوى عالمي وخبرة حقيقية بالسوق المصري.",
    "Book a Consultation": "احجز استشارة", "Need Expert Guidance?": "محتاج رأي خبير؟",
    "Our consultants help you shortlist the best opportunities based on your budget and goals.":
        "مستشارينا يساعدوك تختار أنسب الفرص حسب ميزانيتك وهدفك.",
    "Book Free Consultation": "احجز استشارة مجانية", "Chat with an Advisor": "كلّم مستشار على واتساب",
    "Get in Touch": "تواصل معنا", "Your Name": "الاسم", "Phone Number": "رقم الموبايل",
    "Email (optional)": "البريد الإلكتروني (اختياري)",
    "Tell us what you're looking for...": "قولنا بتدور على إيه...",
    "Request a Callback": "اطلب مكالمة",
}


class HomeText:
    """What index.html needs to render in one language.

    For English every method hands back what it was given, so the English
    home page is unchanged. `places` is the set of area slugs that have an
    Arabic page, so an area links to it when there is one.
    """

    def __init__(self, lang="en", places=None):
        self.lang = lang
        self.ar = lang == "ar"
        self.places = places or {}

    def t(self, text):
        return HOME_AR.get(text, text) if self.ar else text

    def compound(self, compound):
        return display_name(compound) if self.ar else compound.name

    def developer(self, name):
        return developer_ar(name) if self.ar else name

    def area(self, name):
        return area_ar(name) if self.ar else name

    def unit_type(self, name):
        return unit_type_ar(name) if self.ar else name

    def currency(self, code):
        code = code or "EGP"
        return {"EGP": "جنيه", "USD": "دولار", "EUR": "يورو"}.get(code, code) if self.ar else code

    def properties(self, count):
        if self.ar:
            return count_ar(count)
        return f"{count} propert{'y' if count == 1 else 'ies'}"

    def years(self, count):
        return years_ar(count) if self.ar else f"{count} Years"

    def delivery(self, year):
        return f"استلام {year}" if self.ar else f"Delivery {year}"

    def has_area_page(self, name):
        import re as _re
        slug = _re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")
        return self.ar and slug in self.places

    def sample(self, unit, field):
        """A calculator sample unit's name or type; `unit` is the dict the
        API serialises, which carries both languages."""
        if self.ar:
            return unit.get(field + "_ar") or unit.get(field)
        return unit.get(field)

    def js(self):
        """The strings and paths the calculator script needs."""
        keys = ["Bed", "Bath", "EGP", "On request", "Unit", "Areas within your budget: ",
                "month", "quarter"]
        return {"ar": self.ar, "compound_base": "/ar/compound/" if self.ar else "/compound/",
                "text": {k: self.t(k) for k in keys}}
