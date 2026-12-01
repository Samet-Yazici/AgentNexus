# Kullanıcı becerileri ve plugin uyumluluğu

Bu belge `v0.4.0-rc.2` ön sürümünü anlatır. AgentNexus yalnız Claude Code
içindir. Mevcut kurulumlarda yeni wheel kurulduktan sonra
`agentnexus install --scope user` ile yönetilen ajan ve beceriler güncellenmelidir.

## Hafıza ve checkpoint

Bir Nexus becerisinin yüklediği hook, Claude Code konuşmasında daha sonra
çağrılan özel becerileri de etkileyebilir. Bu nedenle beceri ön bilgisindeki
yazma kontrolü `agentnexus hook guard-write session` kullanır. Nexus yazan
ajanlarının kendi `guard-write` kontrolü aynı kalır.

Ana oturumda:

- Projenin normal dosyaları, `memory/`, `checkpoints/` ve `CLAUDE.md`, aktif
  Nexus görevinin dosya kapsamını devralmaz. Normal Claude izinleri geçerlidir;
  hook bir aracı kullanıcı yerine otomatik onaylamaz.
- Projenin `.claude/memory/` ve `.claude/checkpoints/` veri dosyaları yazılabilir.
- Claude'un kullanıcı dizinindeki hafıza/checkpoint alanı yalnız hook girdisindeki
  geçerli ana transcript dizinine ve aynı oturum kimliğine bağlıysa yazılabilir.
  Başka bir projenin bucket'ı veya alt ajan transcript'i izin kaynağı değildir.
- `.agentnexus/` yönetilen dosyaları, `.git/`, Claude ayarları, ajan/skill/plugin
  tanımları ve başka başlatılmış projeler korunur. Mevcut proje hafıza notu
  istisnası sürer; `task-board.md` yönetilen dosyadır.
- Veri istisnaları symlink veya Windows reparse point üzerinden yapılandırmaya
  yönlenmez. Bu, eşzamanlı ve aynı kullanıcı yetkili saldırgana karşı bir dosya
  sistemi sandbox'ı değildir.

Oturum hook'u bir alt ajanda çalışırsa, `agent_id` veya `agent_type` mevcut
olduğu sürece sıkı ajan kontrolüne döner. Eski argümansız `guard-write` da sıkıdır.
Ana oturum notları görev sahipliği oluşturmaz; ajan koruması çalıştı kanıtı sayılmaz.
Fork kullanan özel becerilerin alt ajanları da görev sınırlarına tabidir.

Özel `autoMemoryDirectory`, Git ortak kökü nedeniyle transcript dizininden farklı
bir hafıza bucket'ı veya keyfi proje dışı checkpoint konumları kendiliğinden
güvenilir sayılmaz. Böyle bir düzen için gerçek hedef yolları incelenmelidir;
bu sürüm genel bir dış dizin izni eklemez.

## Kurulu yetenekleri bulmak

```bash
agentnexus extensions list --project-dir <proje> --json
agentnexus extensions list --query design --limit 5 --json
agentnexus extensions list --query superpowers --limit 5
```

Başlıksız veya başlığı desteklenen biçimde ayrıştırılamayan beceriler listelenebilir;
bunlardan otomatik ajan çağrısı izni üretilmez. Üst öncelikli belirsiz kişisel
beceri, daha düşük öncelikli proje metadata'sının iznini de devralmaz.

Katalog şunları okur:

- Proje ve kullanıcı `.claude/skills/<ad>/SKILL.md` başlıkları.
- Aynı kapsamların eski `.claude/commands/*.md` biçimi.
- `installed_plugins.json` sürüm 2 kayıtlarında kurulu ve etkin olduğu görülen
  plugin'lerin standart veya güvenli manifest yollarındaki becerileri/komutları.
- Plugin `.mcp.json` veya desteklenen manifest MCP tanımlarından yalnız sunucu
  adları; komut, ortam değişkeni, URL ve kimlik bilgileri çıktıya taşınmaz.

Plugin etkinliğinde local > project > user ayarı kullanılır. Başka projeye
kurulmuş project/local kaydı kullanılmaz. Kişisel beceri, aynı adlı proje
becerisinden önce gelir. Plugin becerileri `plugin:beceri` adıyla ayrılır.
Nexus'un kendi ad alanı katalogdan çıkarılır; kullanıcı dosyaları değiştirilmez.

Varsayılan çıktı 20, üst sınır 50 kayıttır. Dosya taraması 256 girdide, başlık
16.384 karakterde, JSON okuması 256 KiB'da sınırlanır. Açıklama en fazla 160
karakterdir; gizli/kişisel veya fazla uzun açıklamalar aktarılmaz. Skill gövdeleri
kataloğa veya öğrenme hafızasına kopyalanmaz. Kalıcı indeks/cache oluşturulmaz;
çağrı sırasında güncel metadata yeniden kontrol edilir.

`configured-unverified`, yalnız kurulum/yapılandırma kaydı demektir. Organizasyon
politikası, oturumda yüklenen ayar kaynakları, `--plugin-dir`, managed/synced
beceriler, ek dizinler, karmaşık YAML ve gelecekteki registry biçimleri burada
tam olarak modellenmez. Desteklenmeyen metadata ve kesilmiş tarama durumunda
katalog tam bulunurluk veya yetkilendirme kaynağı olarak kullanılamaz. Gerçek
Skill/MCP bulunurluğunu ve izinlerini Claude Code belirler.

## Görev sırasında kullanmak

Fable ihtiyaç olduğunda küçük bir sorgu yapar ve seçilen beceri kimliğini görev
açıklamasına koyar. Beş yazan uzman (architect, developer, debugger, database,
documentation) `Skill` aracına ve `guard-skill` kontrolüne sahiptir.

Bu kontrol çağrı öncesinde:

1. Mevcut ajan kimliğini ve kendi oturumundaki aktif görevi doğrular.
2. Kataloğu yeniden okuyup tam beceri kimliğini arar.
3. Yalnız modelin çağırabildiği, inline ve yeni skill hook'u olmayan beceriyi
   kabul eder. Belirsiz/bozuk metadata kapalı-başarısızdır.
4. Mevcut görev sahipliği, çalışma alanı, Write/Edit/Bash kontrolleri, test ve
   bağımsız inceleme kapılarıyla devam eder. Bir Skill çağrısı bunların yerine geçmez.

Fable, reviewer, security ve researcher `Skill` almaz. Salt okunur roller dolaylı
yazma aracı kazanmaz. Kullanıcıya özel, hook ekleyen, fork açan veya MCP-only
yetenekler ana oturuma bırakılır; yeni ajanlar mevcut Nexus görev kapsamını
kendiliğinden devralmaz. MCP araçlarının uzmanlara genel erişimi açılmaz.

Örneğin kurulu ve etkin Superpowers plugin'inin uygun inline becerisi görevde
kullanılabilir. Bir 3D tasarım plugin'i MCP sunucusu sağlıyorsa önce gerçek
araç bulunurluğu ve kullanıcı izni ana oturumda değerlendirilir. Katalog bir
sunucu başlatmaz, bağlantı kurmaz veya ücretli işlem denemez.

Mevcut kullanıcı becerileri yardımcı yetenektir; Nexus'un dokuz ajanını, görev
grafiğini veya kapılarını değiştirmez. İkinci bir orkestrasyon döngüsü, otomatik
plugin kurulumu/etkinleştirmesi, sağlayıcı değişimi veya izinsiz ücretli işlem yoktur.
Seçim ve göreve uygunluk model/istem katmanındadır; otomatik seçim başarısı bu
çevrimdışı testlerden çıkarılamaz.

## Mevcut kurulumlara geçiş

Yeni çalışma zamanı ile yönetilen Nexus ajan/skill dosyalarının da yeniden
üretilmesi gerekir. Güncel araçla kullanıcının kendi seçtiği kapsamda `agentnexus
install` bunu yapar; kullanıcı tarafından düzenlenen dosyalar korunur. Yeni bir
konuşma yeni hook tanımlarını yükler. Geliştirme testleri gerçek kullanıcı
kurulumuna dokunmaz ve global Claude ayarlarını değiştirmez.

## Kaynaklar

1 Aralık 2026'da kontrol edilen birincil belgeler:

- [Skill hook'larının ömrü](https://code.claude.com/docs/en/hooks#hooks-in-skills-and-agents)
- [Claude hafıza konumları](https://code.claude.com/docs/en/memory#storage-location)
- [Alt ajanlarda Skill aracı](https://code.claude.com/docs/en/sub-agents#preload-skills-into-subagents)
- [Skill adları ve öncelikler](https://code.claude.com/docs/en/skills)
- [Plugin kapsamı ve etkinlik](https://code.claude.com/docs/en/plugins/install#choose-an-install-scope)
- [Plugin manifest ve yol kuralları](https://code.claude.com/docs/en/plugins/manifest-reference)
