# AgentNexus teknik devir teslim ve bağımsız denetim raporu

Tarih: 30 Kasım 2026, Europe/Istanbul. İncelenen yerel kaynak: `71a0ef8de8554ed642371eaa710881f3d97bae6a`, `feature/learning-engine`.

Mevcut temel korunabilir: **797 test başarılı, 27 canlı test atlandı**. Bununla birlikte test kanıtı, öğrenme gizliliği, Unicode dosya kimliği ve öğrenme durumunun taşınması için yayın öncesi düzeltmeler gerekiyor. Bu rapor kaynak düzeltme onayı öncesindeki durumu kaydeder; hiçbir bulgu bu oturumda düzeltilmiş sayılmamalıdır.

## 1. Doğrulanan başlangıç durumu

| Konu | Sonuç |
|---|---|
| Yerel depo | `<local-checkout>/AgentNexus` |
| Paket sürümü | `pyproject.toml` ve kurulu metadata: `0.3.0`; öğrenme değişiklikleri CHANGELOG'da yayımlanmamış |
| Aktif dal / HEAD | `feature/learning-engine` / `71a0ef8` |
| Yerel main ve origin/main | `7d32c00`; uzaktan eski |
| Yerel öğrenme serisi | main üzerinde 6 commit; 18 dosyada 3441 ekleme, 14 silme |
| Başlangıç kullanıcı değişikliği | İzlenen dosyalarda fark yok; **izlenmeyen `uv.lock` var**, korunmuştur |
| Worktree / stash / tag | Tek yerel worktree; stash ve tag çıktısı boş |
| GitHub görünürlüğü | Bağlı GitHub aracından salt okunur kontrol: private, arşivlenmemiş |
| Gerçek uzak main | `8a5cc10e7835ff8d3c6689238058200f1bc9dabc`; yerel main'den 5 commit ileride |
| Uzak main farkı | İki README ve üç `docs/assets/*.svg`; ürün Python kodu değişikliği yok |
| Yerel geliştirme HEAD'inin GitHub'da bulunması | GitHub commit sorgusu `71a0ef8` için 422 / commit bulunamadı döndürdü; bu HEAD için uzak CI kanıtı elde edilmedi |
| Proje AGENTS.md | Yoktu; kullanıcının açık isteğiyle kökte oluşturuldu |

GitHub karşılaştırması: [yerel taban ile uzak main](https://github.com/Samet-Yazici/AgentNexus/compare/7d32c00...8a5cc10). GitHub sorguları pull/fetch/merge yapmadı; yerel referanslar değiştirilmedi. Uzak commit bulunamaması, herhangi bir başka uzak dalın bulunmadığını tek başına kanıtlamaz.

## 2. İnceleme kapsamı ve kanıt yöntemi

104 izlenen dosyanın içerik özetleri alındı. Kaynak, test ve benchmark alanındaki **62 Python dosyası** AST ile ayrıştırıldı; import, sınıf, fonksiyon ve test envanteri çıkarıldı. Ürün kaynakları 11.387, testler 9.041 satırdır. 36 Markdown belge/şablonun başlık ve hash envanteri çıkarıldı. Derin elle inceleme özellikle CLI/guard, görev/kapı, dosya sistemi, doğrulama, transcript onayı, öğrenme ve durum taşıma akışlarına odaklandı. Envanter ve test başarısı, her satırın hatasızlığına veya bütün olası davranışların doğrulanmasına eşit değildir.

Önceki devir raporu, mimari ve sürüm planları, güvenlik sınırları, öğrenme belgesi, platform belgesi, roadmap ve değişiklik geçmişi karşılaştırıldı. Belgelenmiş sınırlamalar ile bu denetimin yeni yeniden üretimleri aşağıda ayrıldı. Yeni bir ajan takımı, dış ücretli servis veya bağımlılık kullanılmadı.

Kanıtlar Git tarafından zaten yok sayılan `validation-evidence/takeover-2026-11-30/` dizinindedir:

- `pytest.xml`: 824 toplanmış test, 797 başarılı, 27 skip, sıfır hata/başarısızlık.
- `probes.py`, `probes.json`: gerçek kaynak üzerinde, geçici projelerde yeniden üretimler; yalnız sahte anahtar kullanır.
- `output-memory.json`: doğrulama çıktısının bellek ölçümü.
- `bench-cli.json`, `bench-learning.json`: yerel performans ölçümleri.
- `inventory.json`, `baseline-hashes.json`: kapsam ve kaynak hash'leri.

## 3. Mimari ve bağımlılık haritası

```mermaid
flowchart TD
 U[Kullanıcı ve nexus giriş skill'i] --> O[Fable merkezi orkestratör]
 O --> A[Sekiz uzman ajan]
 O --> C[CLI begin ve finish]
 A --> H[Claude Code araçları ve guard hook'ları]
 H --> C
 C --> T[TaskStore ve Board]
 C --> V[Test çalıştırma ve fingerprint]
 C --> G[Kalite kapıları]
 C --> W[Git görev ve bütünleştirme worktree'leri]
 T --> S[Proje durum dizini ve günlük]
 C --> L[Deterministik öğrenme motoru]
 L --> P[Bütçeli görev paketi]
 P --> A
 W --> F[Kullanıcı dalına yalnız fast-forward]
```

| Alan | Modüller | Sorumluluk ve bağımlılık |
|---|---|---|
| Giriş ve CLI | `entry`, `__main__`, `cli`, `cli_tasks`, `cli_flow`, `cli_runtime`, `cli_state`, `cli_learn` | argparse, komut yönlendirme; konsol girişinde hook için hafif yol |
| Görev çekirdeği | `tasks`, `settings`, `gates` | Durum makinesi, bağımlılık grafiği, kapsam çakışmaları, sahiplik, tur, düzeltme sınırı ve kapılar |
| Durum ve dosya sistemi | `state`, `fsutil` | Kullanıcı/proje konumu, SHA zinciri, snapshot, kurtarma, yedek, kilit ve atomik dosya yazımı |
| Git çalışma alanı | `workspace`, `cli_flow` | Görev branch/worktree'si, checkpoint, squash entegrasyon, yeniden test, kontrollü apply |
| Kanıt ve kimlik | `verify`, `fingerprint`, `approvals`, `userauth` | Gerçek subprocess sonucu, içerik bağı, transcript'ten model/ajan, etkileşimli onay ve isteğe bağlı parola |
| Koruma | `guards`, `hooks` | Orkestratör izin listesi; writer ret listesi; Write/Edit kapsamı; hook kimliği ve gözlem |
| Öğrenme | `learning`, `cli_learn` | Proje günlüğü, kanıt ağırlıkları, aday/verified/active döngüsü, eleme, ilgililik ve paket seçimi |
| Kurulum | `installer`, `manifest`, `providers/base`, `providers/claude_code`, `providers/__init__` | Planla/uygula, namespace ve hash sahipliği, 9 ajan ve 11 skill; yalnız Claude Code |
| Hafıza ve sağlık | `memory`, `detect`, `doctor` | Proje keşfi, hafıza şablonları, sağlık ve platform ortamı |
| Model ve metrik | `profiles`, `models`, `metrics` | Profil/fallback, isteğe bağlı canlı probe, transcript kullanımı, yerel metrikler |

Çalışma zamanı bağımlılık listesi boştur; Python standart kütüphanesi kullanılır. Geliştirme ekstra bağımlılığı `pytest>=7`, derleme backend'i `setuptools>=61`'dir. Git worktree özellikleri için `git`, ajanların çalışması için dış Claude Code gerekir. Doğrudan API SDK'sı yoktur. `models.live_probe` açıkça istendiğinde Claude CLI üzerinden ücretli çağrı yapabilir; bu devir teslimde çağrılmadı.

Dokuz ajan: orchestrator, architect, developer, debugger, reviewer, security, researcher, database, documentation. Balanced profilinde orkestratör Fable, fallback zinciri Fable/Opus/Sonnet'tir. Economy profilinin mevcut Sonnet seçimi bir önceki ürün kararıdır; bu oturumda değiştirilmedi. Reviewer/security'nin Bash/Write/Edit araçları yoktur; kararlarını orkestratör kaydeder.

## 4. Testlerin yeniden üretimi ve kanıt güvenilirliği

Ortam: macOS 27.2.1, ARM64, Python 3.13.9, pytest 9.2.0; paket mevcut `.venv` üzerinden kaynak ağacına bağlıdır.

```bash
AGENTNEXUS_LIVE=0 PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest -q -p no:cacheprovider --basetemp=/private/tmp/agentnexus-takeover-pytest-b-20261130 --junitxml=/private/tmp/agentnexus-takeover-b-20261130.xml
```

Sonuç: **797 passed, 27 skipped in 131.10s**. Learning modülü 123 parametrik vaka içerir; önceki rapordaki 674 deterministik teste eklenerek 797'ye ulaşır. Skip'lerin tamamı `tests/live/` altındadır. Başlangıç sırasında iki ayrı geçici dizinde açılan test süreçleri örtüştü; her iki XML de 797/27 ve sıfır hata gösteriyor. Süreyi tek süreç performans referansı olarak kullanmıyorum.

Güçlü mevcut kapsam: kurulumun tekrar çalıştırılması, kullanıcı dosyasını koruma, journal kurtarma/rotasyon, süreç kilitleri, paralel komutlar, worktree izolasyonu, entegrasyon başarısızlığında geri alma, testlerin değiştirilmesinde review, düzeltme sınırları, replay koruması, Unicode/boşluk yolları ve çıktı kodlaması. Yeni örnekler mevcut testlerin kapsamadığı birleşimleri gösterdi: Unicode eşdeğer dosyada paralel kapsam, shared test sırasında içerik değişimi, tur değişimi, uzun metin artı anahtar, öğrenme ile state location/backup birleşimi.

Öğrenme testlerindeki terminal ve ana oturum fixture'ları kimlik doğrulamayı taklit eder. Bunlar iş kuralı testidir; gerçek insan kimliği veya işletim sistemi güvenlik sınırı kanıtı değildir. `AGENTNEXUS_LEARNING_STRICT` öğrenme testlerinde hataların yutulmasını engeller; üretimde öğrenme hook hataları görevi bozmayacak şekilde yutulabilir (`cli_flow.py:545`, `:768`).

Önceki `validation-evidence/learning-live.log`, iki senaryonun assert'leri geçmesine rağmen teardown'da global `settings.json` farkı bildiriyor: **2 passed, 1 error**. Dosyayı kimin değiştirdiği bu kayıttan çıkmaz; eşzamanlı başka süreç olasılığı da dışlanamaz. Tamamen temiz bir canlı öğrenme koşusu diye sunulamaz. Sonraki üç guard senaryosu ayrı bir koşuda geçmiştir. Yeni canlı test başlatılmadı.

## 5. Önceliklendirilmiş bulgular

Sınıflandırma bu ürünün güvenilirlik ve gizlilik etkisine göredir. **Kritik: 0, yüksek: 7, orta: 7, düşük: 2.** Kritik bulunmaması, kritik hata olmadığının kanıtı değildir. Her satırdaki yeniden üretim `probes.json` anahtarıyla eşleşir; statik bulgular ayrıca işaretlidir.

### Y01 - Yüksek - Shared doğrulama test edilen eski içeriği yeni içeriğe bağlıyor

**Kanıt:** `src/agentnexus/cli_flow.py:524`, `:535`, `:537`; `gates.py:254`. Shared kipte fingerprint yalnız test bittikten sonra alınır. Test GOOD içeriğini kontrol edip aynı dosyayı BAD yaptığında exit 0, BAD içeriğinin fingerprint'i ve tests=pass üretildi (`shared_test_modified_content`). Ayrı bir writer aynı aralıkta yazarsa da eski koşu yeni içeriğin kanıtı olabilir. Sandbox altında shared fallback olduğu için pratik bir akıştır.

**Düzeltme:** başlangıç ve bitiş fingerprint'i eşit değilse kanıtı geçersiz say; doğrulama ile tamamlama arasındaki bağı da koru. Worktree davranışının eşdeğer garantisini shared için açıkça tanımla.

### Y02 - Yüksek - Fingerprint alınamaması ve sembolik bağlar tazelik kontrolünü etkisizleştiriyor

**Kanıt:** `gates.py:141` yalnız iki değer de doluysa farklılığı reddeder. `fingerprint.py:61`, `:73`, `:81` sembolik bağ hedefini kapsamaz ve limit/OSError durumunda None döndürür. Önceden geçen test varken boyut bütçesi aşılınca tests=pass kaldı (`unavailable_fingerprint`); bağ A'dan B'ye çevrildiğinde özet aynı kaldı (`symlink_retarget_invisible`). Limit denemesi dosya şişirmek yerine süreç içindeki MAX_BYTES değerini geçici olarak düşürür.

**Düzeltme:** zorunlu kanıtta eksik fingerprint açık bir engel olmalı; bağları reddet veya bağ metni/hedef kapsamı için belirgin, güvenli bir politika uygula. I/O hatasını başarılı doğrulamadan ayır.

### Y03 - Yüksek - Unicode eşdeğer dosyalar paralel görev çakışmasını kaçırıyor

**Kanıt:** `tasks.py:136`, `gates.py:67` yalnız casefold yaparken `guards.py:497` NFKC ve casefold kullanır. Yerel dosya sisteminde NFC `café.py` ve NFD yazımı **aynı fiziksel dosya**; `scopes_overlap` False döndürüyor (`unicode_alias`). İki shared görev aynı dosyada paralel başlatılabilir; scope gate aynı yolun diğer biçimini yanlışlıkla kapsam dışı da sayar.

Linux için ayrıca statik çıkarım: harf duyarlı bir dosya sisteminde `SRC/a.py` ve `src/a.py` farklıdır; casefold kullanan gate bunları eşlerken literal fingerprint farklı kapsamı izler. Bu Linux senaryosu burada çalıştırılmadı.

**Düzeltme:** çakışma, write guard, scope gate ve fingerprint aynı yol kimliği politikasını kullanmalı; Linux'un harf duyarlılığı korunurken macOS/Windows alias'ları test edilmelidir.

### Y04 - Yüksek - Uzun öğrenme metnindeki gizli bilgi kalıcı günlüğe giriyor

**Kanıt:** `learning.py:218` uzun metni secrets taramasından önce harmful döndürür; `:498`, `:532`, `:541`, `:557` bu metni invalid kural olarak saklar. 400 karakteri aşan dolguya sahte `sk-` anahtarı eklenince kullanıcıya rejected/invalid dönerken anahtar günlükte bulundu (`long_learning_secret`). Bu, "gizli metin hiç saklanmaz" davranışını ihlal eder.

**Düzeltme:** boyutu aşan ham metni hiç saklama; tüm saklama yollarından önce gizli bilgi kontrolünü uygula. Ret kaydına ham metin veya onun anahtar doğrulamada kullanılabilecek özeti girmemeli. Gerekçe ve diğer metadata alanları da gözden geçirilmeli.

### Y05 - Yüksek - Maskelenen çıktı başarısız test kimliğinden sızıyor

**Kanıt:** `verify.py:148` failing listesine `parse_failures(output)` koyarken yalnız `:149` tail'i maskeler. `cli_flow.py:274`, `:278` bu kimlikleri kalıcı `test-results.md`'ye de aktarır. Sahte anahtar içeren parametrik pytest kimliğinde tail temiz, failing alanı açık kaldı (`secret_in_failing_test_id`).

**Düzeltme:** test kimlikleri dahil bütün kalıcı/ajanlara aktarılan alanları saklamadan önce temizle. Komut satırının bugün maskesiz saklandığı zaten SECURITY'de belgelenmiş bir sınırdır; düzeltme kapsamı komutların güvenli gösterimini de değerlendirmeli.

### Y06 - Yüksek - Öğrenme hafızası state backup ve location akışında korunmuyor

**Kanıt:** `state.py:295` yedeklemede yalnız dört eski durum dosyasını seçer; `cli_state.py:159`, `:191` taşıma learning dizinini kopyalamaz. İki kuraldan sonra backup'ta learning yok; user -> project konum değişiminde görünen kural sayısı 2 -> 0 oldu (`learning_state_lifecycle`). Eski günlük diskte kalır, fakat artık etkin hafıza değildir. Geri dönüşte hedefteki eski öğrenme geçmişi de yanlışlıkla yeniden kullanılabilir.

**Düzeltme:** learning günlüğü, kilidi ve arşivleri için açık backup/taşıma sözleşmesi; tasks ve learning için tutarlı kilit sırası; geçiş başarısızlığında eski konumla devam. Öğrenme-only projelerde backup önkoşulu da test edilmeli.

### Y07 - Yüksek - Koşu eski turda başlayıp yeni turun kanıtı olarak kaydediliyor

**Kanıt:** `cli_flow.py:514`, `:525`, `:538`; `tasks.py:730`, `:814`. Başlangıç turu saklanıp karşılaştırılmıyor; `record_test` kaydı o andaki epoch ile etiketliyor. Kontrollü araya giren changes-requested işlemiyle başlangıç epoch=1, bitiş ve kayıt epoch=2, tests=pass üretildi (`test_crosses_round`). Aynı oturumun yeni turuna eski test taşınmış olur.

**Düzeltme:** koşu başında task/epoch/session/claim ve içerik bağını al; kayıt anında aynı yürütme nesli sürmüyorsa sonucu yalnız eski koşu kaydı olarak tut veya reddet. Zaman damgası tek başına yeterli değildir.

### O01 - Orta - Bağımsız inceleme eksik kimlik kanıtıyla geçebiliyor

**Kanıt:** `tasks.py:755`, `gates.py:297`, `:306`, `approvals.py:239`. Transcript'ten uygulayıcı olduğu kanıtlanırsa review reddediliyor; issuer bulunamazsa aynı reported review kabul ediliyor (`unverified_review`). Writer guard da düz `task review --reviewer reviewer` çağrısını engellemiyor. Orkestratörün review'ü yazması mevcut tasarımın bir parçasıdır; bu kayıt gerçek reviewer kararına bağlı değildir.

Bu önceki rapordaki R6'nın açık kalan bölümüdür, yeni keşfedilmiş bir kriptografik açık diye sunulmamalı. **Düzeltme:** bildirilen karar ile harness tarafından doğrulanmış bağımsız karar ayrı strength alanı taşımalı; gerekli review'de doğrulanamayan kayıt sessiz PASS olmamalı. Reviewer'a yeni yazma aracı vermeden, mevcut PostToolUse/harness imkanı önce ücretsiz fixture'larla incelenmeli.

### O02 - Orta - İç içe farklı proje writer guard'dan geçiyor

**Kanıt:** `guards.py:383`, özellikle `:396`; `_check_cd_stays` de alt dizinleri izinli sayar (`:377`). Alt dizinde ayrıca initialize edilmiş bir proje farklı `project_id` almasına rağmen `--project-dir <nested>` kabul edildi (`nested_project_access`). Varsayılan disk ayrımı doğrudur, fakat çağrı yetkisi proje kökü yerine dizin altlığıyla kontrol ediliyor.

**Düzeltme:** açık hedefin canonical AgentNexus kökü çağıranın köküyle eşleşmeli; gerçek görev worktree'si aynı projeye çözümlenmeli. SESSION argümanı ve çevre kimliği taklidine yönelik izinleri de birlikte denetle. Bunlar aynı kullanıcıya karşı sandbox güvenlik sınırı sağlamaz.

### O03 - Orta - Test çıktısı saklama sınırı çalışma belleğini sınırlamıyor

**Kanıt:** `verify.py:123`, `:133`, `:141`, `:148`; stdout/stderr tamamı communicate ile tutulur ve birleştirilir. 1 MiB çıktı ~3,15 MB, 16 MiB çıktı **50,36 MB Python peak allocation** oluşturdu; kayıtlı tail iki durumda da 3000 karakterdir (`output-memory.json`). Bu ölçüm tüm süreç RSS'i değildir. Sınırsız çıktı bellek tükenmesine yol açabilir. `workspace.py:476` diff'i de kesmeden önce bütünüyle toplar.

**Düzeltme:** akıştan sınırlı ring buffer, sınırlı test kimliği ayrıştırma, stdout/stderr deadlock koruması ve çıktı kotası; POSIX/Windows süreç ağacı kapatma garantisini koru.

### O04 - Orta - Öğrenme red-green puanı komut ve zaman ilişkisini doğrulamıyor

**Kanıt:** `learning.py:866`, `:872`, `:885`, `:895` herhangi bir fail ve pass birlikteliğine bakar. Farklı iki komut ve pass'ten daha geç bir fail içeren kayıtta red-green kanıtı eklendi, ajan notu verified oldu (`learning_false_red_green`). Örnek harvest API'sine sentetik yapılandırılmış geçmiş verir; CLI'nin bütün kapılarından geçmiş gerçek görev örneği değildir. Ancak normal change görevlerinde reproduction kapısı yoktur ve geçmişten farklı komutlu fail taşınabilir.

**Düzeltme:** yalnız executed, aynı komut, red başlangıcı green'den önce ve ilgili görev/tur/fingerprint ilişkisi doğrulanmış koşular puanlanmalı; gerekiyorsa ortak kanıt seçici kullan.

### O05 - Orta - Öğrenme notu kotası ve karar ekranı transaction dışında kontrol ediliyor

**Kanıt (statik):** `cli_learn.py:250`, `:255`, `:261`; iki paralel komut ikisi de not sayısını 3'ten az görüp kilit içinde ayrı ayrı ekleyebilir. Görevin active kontrolü de kilit öncesindedir. `:283`, `:289`, `:294` approve ekranında gösterilen kural ile transaction'da onaylanan güncel kural arasında digest kontrolü yoktur. State location da kaynak kilidini bırakıp hedef kilidini sonradan alır (`cli_state.py:169`, `:180`).

**Düzeltme:** yetki/kota kontrollerini ilgili transaction içine taşı; kullanıcıya gösterilen kuralın içeriği ve kapsamı değiştiyse onayı yenile; taşıma için iki konuma ve learning'e yayılan tek işlem sözleşmesi oluştur. Bu yarışlar gerçek paralel süreçlerle ayrıca regresyona dönüştürülmeli.

### O06 - Orta - Kurulum kontrolü ile yazma arasında kullanıcı düzenlemesi ezilebiliyor

**Kanıt:** `installer.py:232`, `:238`, `:239`; hash kontrolü ve atomik replace arasında başka bir yazma için pencere vardır. Gerçek geçici kurulumda save_manifest sınırına eklenen kontrollü başka writer, USER EDIT dosyası oluşturdu; sonraki replace bunu ezdi (`installer_check_use_race`). Bu, gerçek zamanlı saldırı veya global kurulum denemesi değildir; deterministik interleaving örneğidir. `fsutil.safe_join:47` yol kontrolü de sonraki I/O ile atomik değildir.

**Düzeltme:** aynı hedefin kurulum/kaldırma işlemlerini ortak kilitle seri yap; yeni dosyada no-clobber yazımı; değişen hedefi tekrar doğrulama ve gerektiğinde güvenli durma/yedekleme. Kullanıcı editörü bu kilidi kullanmayacağı için kilit tek başına mutlak overwrite güvencesi sağlamaz; sözleşmeyi gerçek garantiyle sınırla.

### O07 - Orta - Öğrenme günlüğü her okumada tüm tarihçe ve kopyalarla büyüyor

**Kanıt:** `learning.py:437`, `:445`, `:676`, `:694`; `state.py:154` tüm geçerli kayıtları listeye alır, Book her kural olayını deepcopy ile snapshot olarak da tutar. Task günlüğünde rotasyon var (`tasks.py:1232`), learning için eşdeğeri yoktur. Tek kuralın büyüyen kanıt listesi her güncellemede yeniden yazıldığı için olay sayısına göre toplam disk büyümesi de artabilir. 1000 farklı kuralı yükle+seç yerelde 59,3 ms; uzun güncelleme tarihçesi bu benchmark'ta yoktur.

**Düzeltme:** uyumlu snapshot/checkpoint ve arşiv politikası; sıradan paket seçiminin eski tarihçeyi yüklemesini önleyen doğrulanmış görünüm; rollback/doctor ve zincir bütünlüğü testleri. Ölçmeden kalıcı önbellekle eski kural dağıtma.

### D01 - Düşük - Paket bütçesi bölümün tamamını kapsamıyor

**Kanıt:** `learning.py:788` yalnız kural satırlarını sayar; `:816` başlık ve güvenlik açıklamasını sonra ekler. 40 tahmini token bütçesinde satırlar 18, bölümün bütünü **70** oldu (`token_budget`). `docs/LEARNING.md:148` bütün bölüm bütçesi diye anlatır. Opsiyonel ders notu da ayrıca eklenebilir.

**Düzeltme:** sabit overhead dahil seç veya ayarın anlamını açıkça kural gövdesi bütçesi olarak adlandır. Karakter/4 tahmini gerçek model token sayısı değildir; özellikle Türkçe ve Unicode için ölçüm iddiasını sınırlı tut.

### D02 - Düşük - Dağıtım belgeleri ve doğrulama sürümleri uyuşmuyor

**Kanıt:** `CONTRIBUTING.md:3`, `:33`, `:40` yeni provider katkısı ve artık var olmayan PLANNED kaydını anlatır; ürün kararı Claude Code-only'dir. `docs/PLATFORMS.md:11` 650 test, eski devir raporu `:240` 674 test, bu HEAD 797 testtir. Yerel referanslar da uzaktan eski. Önceki CI/canlı sonuçları güncel öğrenme HEAD'ine taşınamaz.

**Düzeltme:** belgeleri sürüm/SHA/platform ile tarihli kanıta bağla; önce uzak README/SVG farkları korunarak yerel gelişmeyle kontrollü uzlaştırılmalı. Dokümantasyon değişikliği için ürünün sağlayıcı kapsamını genişletme.

## 6. Öğrenme motorunda doğrulanan geliştirmeler

Altı commit'lik seri öğrenme çekirdeğini, CLI'yi ve güvenlik düzeltmelerini getiriyor. Güncel kaynakta doğrulananlar:

- Model çağrısı olmadan ağırlıklı puanlama; aynı kanıt türünün puanı tekrarla sınırsız artmıyor.
- Makine kuralları, ajan notları, kullanıcı düzeltmesi ve güvenlik/review bulguları ayrılıyor.
- Varsayılanda ajan/review/security serbest metni kullanıcı onayı olmadan aktarılmıyor.
- NFKC temizlik, zararlı kalıp ve gizli bilgi elemesi; aktarmadan önce yeniden kontrol. Y04 bunun uzun metin istisnasını gösteriyor.
- Ana oturum user correction işareti ile alt ajan kimliği taşınıyor; düz CLI kısaltmaları recursive olarak kapalı (`cli.py:178`).
- Proje id'si, kilitli append-only learning günlüğü, konu/kapsam sıralaması, eskime ve çelişki işlemleri mevcut.
- Orkestratör prompt'u büyütülmeden görev paketine seçilmiş bilgi ekleniyor.

Kalan güven sınırları önceki belgelerde de açıktır: aynı kullanıcı yetkili süreç günlüğü ve transcript'i yeniden oluşturabilir; checksum imza değildir; ana oturum yanlış anladığı bir ifadeyi kullanıcı düzeltmesi diye kaydedebilir. Zararlı metin elemesi Türkçe/İngilizce regex filtresidir, anlamsal doğrulama değildir. Onaylanmış görünse bile öğrenilmiş içerik görev/kapı/izin üzerinde yetki kaynağı yapılmamalı.

Kullanıcı onayı için `cli_tasks.py:727` terminal varlığını, Claude ortam işaretlerini ve POSIX süreç atalarını kontrol eder; süreç sorgusu başarısızsa `:722` False döner, Windows için ata kontrolü yoktur. Bu bir insan kimliği kanıtı değildir. `userauth.py:33`, `:47`, `:83` isteğe bağlı tuzlu PBKDF2-HMAC-SHA256 ve sabit zamanlı karşılaştırma sağlar; aynı kullanıcının dosyayı değiştirme yetkisine karşı koruma sağlamaz. Bu sınırlar mevcut belgelerde belirtilmiştir. Üretim güvenliği için bunları gerçek kimlik doğrulama diye büyütmek yerine kapı sonucunda onay gücünü açık göstermek gerekir.

## 7. Performans ve model/token maliyeti

Bu ölçümler ücretsiz yerel benchmark'lardır; CLI ve learning benchmark süreçleri örtüştüğü için rakamlar keşif temel çizgisidir. Tarihsel tek koşularla hızlanma/yavaşlama yüzdesi çıkarılmamalıdır.

| Ölçüm | Sonuç |
|---|---:|
| Orchestrator Bash hook medyanı, 15 tekrar | 40,1 ms |
| Writer Bash hook medyanı | 40,4 ms |
| Write hook medyanı | 40,8 ms |
| task list / show medyanı | 65,4 / 63,8 ms |
| Öğrenme kapalı begin / finish, 5 tekrar | 437,6 / 917,7 ms |
| Öğrenme açık, kural yok begin / finish | 427,0 / 885,9 ms |
| Öğrenme açık, ilgili 50 kural begin / finish | 468,3 / 917,2 ms |
| Paket baytı, kapalı / kuralsız / 50 kural | 1300 / 1316 / 2302 |
| 50 ilgili kuraldan seçilen | 6 kural, gövde tahmini 192 token |
| Tüm 50 kural gövdesi tahmini | 1640 token |
| 1000 kural yükleme ve seçim | 59,3 ms; günlük 742.509 bayt |

192/1640 yalnız öğrenme bölümünün kural gövdelerini karşılaştırır; bütün görevin model maliyeti veya başarı oranı değildir. Token/model çağrısı azaltmada korunacak mevcut tercihler: batched begin/finish, tek satır delegasyon ve dosyadan packet, değişmeyen içerikte test reuse, hafif hook girişi, Fable'ın iki araçla ve medium effort ile çalışması. Optimizasyon Y01/Y02/Y07 gibi kanıt hatalarını kapattıktan sonra yapılmalı; güvenlik kontrolünü kaldırmak optimizasyon sayılmaz.

## 8. Platform ve dağıtım hazırlığı

[Önceki CI koşusunun](https://github.com/Samet-Yazici/AgentNexus/actions/runs/46026774417) 23 işi GitHub bağlı aracından yeniden okundu; tamamı success. macOS/Windows/Ubuntu matrisleri, Debian/Fedora container'ları, iki Claude presence işi ve build işi dahildir. Bu geçmiş kanıt, `71a0ef8` öğrenme HEAD'inin aynı platformlarda geçtiği anlamına gelmez. Presence işi bir model oturumu açmadan CLI keşfini/kurulumu sınar.

| Hedef | Bu devir teslimdeki kanıt |
|---|---|
| macOS ARM64 / Python 3.13.9 | Mevcut HEAD'de 797/27 ve geçici yeniden üretimler |
| macOS Intel, Linux ve Windows / Python 3.10-3.13 | Önceki CI koşusu yeşil; öğrenme HEAD'i yeniden çalıştırılmadı |
| Claude Code canlı davranış | Önceki macOS kayıtları; öğrenme koşusunda teardown hatası var |
| Linux/Windows canlı ajan ve hook davranışı | Doğrulanmadı; POSIX komut rewrite varsayımı açık |
| Wheel/sdist | Önceki CI build yeşil, 20 şablon kontrolü mevcut; yeni HEAD için temiz wheel kurulum testi yapılmadı |

Mevcut venv'de build paketi var, setuptools metadata'sı yoktur. Bağımlılık indirilmedi; temiz build ayrı kabul adımıdır. Workflow yalnız main push ve pull_request olaylarında çalışır; feature dalını push etmek tek başına bu workflow'u başlatmaz. PR/push için ayrıca kullanıcı onayı gerekir.

## 9. Önceliklendirilmiş geliştirme planı ve kabul kriterleri

Plan onaydan sonra küçük değişiklik gruplarıyla uygulanmalıdır. Mevcut mimari, dokuz ajan, Fable ve bağımlılıksız çekirdek korunur.

| Sıra | Somut kapsam | Ölçülebilir kabul |
|---|---|---|
| 1 | Y04/Y05 gizlilik | 399/400/401/1600 karakter sınırlarında sahte anahtar; test id, komut gösterimi ve metadata taraması. Hassas ham değer journal/snapshot/memory/packet/export'ta sıfır eşleşme; normal kimlikler kullanılabilir kalır. |
| 2 | Y01/Y02/Y07 test kanıtı | Shared ve worktree'de test sırasında dosya/tur/sahip değişikliği kanıtı geçersiz kılar. None/limit/I/O/bağ değişimi sessiz PASS üretmez. Aynı içerikte geçerli test reuse çalışmaya devam eder. |
| 3 | Y03/O02 yol ve proje kimliği | NFC/NFD aynı fiziksel dosyada iki yazan shared görev birlikte başlayamaz. Linux'ta farklı harfli dosyanın scope/fingerprint davranışı tutarlı. İç içe proje erişimi reddedilir; aynı projenin worktree'si kabul edilir. |
| 4 | Y06/O05/O06 durum ve yarışlar | user -> project -> user turunda kural/karar/tarihçe korunur; backup'tan geri yüklenir. Aktif veya eşzamanlı geçiş güvenli durur ya da tutarlı tamamlanır. 20 paralel not isteği kotayı aşmaz. Kurulum yarış örneği kullanıcı dosyasını ezmez. |
| 5 | O01/O04 öğrenme ve review kanıtı | Farklı komutlu/ters zamanlı/reported fail red-green puanı üretmez. Eksik issuer bağımsız inceleme diye sessiz geçmez; orkestratörün gerçek reviewer sonucunu kaydetme akışı korunur. |
| 6 | O03/O07/D01 kaynak ve performans | 1/16/64 MiB test çıktısında Python allocation artışı yaklaşık çıktı boyutuyla büyümez; 64 MiB koşuda hedef <16 MiB ek Python allocation. Timeout tüm alt süreçleri kapatır. Başlık dahil seçilen bölüm tanımlı bütçeyi aşmaz. |
| 7 | Platform ve paket | Düzeltme SHA'sında tanımlı 23 CI işi yeşil, mevcut 797 deterministik vaka ve yeni regresyonlar başarılı; canlı skip yalnız açık onay kuralıyla. Temiz wheel/sdist, 9 ajan/11 skill, kurulum/kaldırma ve kullanıcı dosyası koruma testi üç işletim sisteminde geçer. |
| 8 | Belgeler ve GitHub hazırlığı | Uzak README/SVG commit'leri korunarak uzlaştırma önerisi, güncel Türkçe/İngilizce README ve CHANGELOG, sürüm/SHA'ya bağlı kanıt tablosu, güvenlik iletişim metni ve yayın kontrol listesi hazırlanır. Yayın yapılmaz. |

Performans kabulü için onay sonrası **tek benchmark süreciyle**, aynı makine/yorumlayıcıda en az 25 CLI tekrarı ve 9 lifecycle tekrarı yeni temel çizgi alınmalı. Boş öğrenme maliyeti hedefi medyanda kapalıya göre %10 içinde, ilgili 50 kuralda %15 içinde; ölçüm gürültüsü ve dağılım raporlanmalı. 1000 ve 10.000 kuralda yalnız kural sayısı değil olay/güncelleme tarihçesi de değiştirilerek p50/p95, disk ve bellek ölçülmeli; güvenilir snapshot sonrasında aynı temel çizgiye karşı değerlendirilmelidir.

Otonom başarı ve model maliyeti için ayrı ücretli onay sonrası, aynı senaryo ve giriş durumunda öğrenme açık/kapalı en az 10 eşleştirilmiş tekrar önerilir. Kabul: doğruluk/kapı ihlali kötüleşmez, tekrar eden hata sayısı artmaz; hedef toplam model çağrısı veya output token medyanında en az %10 düşüş. Küçük örneklem güven aralığıyla raporlanır; hedef tutmazsa iyileşme iddia edilmez. Canlı global yapılandırma hash farkı varsa koşu başarısız sayılır ve neden araştırılır.

## 10. Açık kalan kararlar ve teslim durumu

Kaynak düzeltmelerine başlamadan bu planın kapsam onayı gerekir. En dar ilk uygulama grubu gizlilik ile test kanıtı düzeltmeleridir; bunlar sonraki performans çalışmasının güvenilir ölçülmesini sağlar. Remote belge farklarının birleştirilmesi, push/merge/release ve canlı testler bu onayla otomatik yetkilendirilmiş sayılmaz.

Bu oturum yalnız yeni kök `AGENTS.md`, bu rapor ve gitignore kapsamındaki kanıt dosyalarını ekledi. Mevcut ürün kaynakları, testler, benchmark'lar, eski belgeler ve `uv.lock` değiştirilmedi. Global Claude/Codex ayarları, izinler, Git geçmişi ve depo görünürlüğü değiştirilmedi. Yeni kurulum, canlı Claude çağrısı veya yayın yapılmadı.
