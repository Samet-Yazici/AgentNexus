# AgentNexus

[English](README.md)

AgentNexus, yapay zekâ kodlama araçları için açık kaynaklı ve platformlar arası
bir orkestrasyon katmanıdır. Bir **uzman ajan ekibi**, bir dizi **iş akışı
skill'i** ve **proje başına kalıcı bellek** kurar; böylece her oturum bir
öncekinin öğrendiklerinden başlar. v0.2.0 ile bunlara bağımlılıkları, dosya
çakışması önlemeyi, kalite kapılarını, sınırlı kendini onarmayı ve oturum
kurtarmayı **kodla zorlayan** bir görev çalışma zamanı eklendi.

> **Durum: v0.2.1 (alfa).** **Claude Code birincil sağlayıcıdır** ve
> uygulanmış tek sağlayıcıdır; Codex ve Gemini CLI, Claude Code entegrasyonu
> kararlı ve doğrulanmış olana dek bekliyor (seçilirlerse açık bir
> "uygulanmadı" hatası verilir). Doğrulanmış yetenek matrisi:
> [docs/CLAUDE-CODE.md](docs/CLAUDE-CODE.md).

**Bir kez kur, her yerde kullan:**

```bash
pipx install .            # yerel kopyadan; henüz PyPI'da değil
agentnexus install        # bir kez, ~/.claude içine
cd herhangi/proje && claude  # sonra: /nexus testleriyle OAuth girişi ekle
```

`/nexus` dizinin boş mu, yeni proje mi, mevcut kod tabanı mı yoksa AgentNexus
projesi mi olduğunu algılar; proje belleği oluşturmadan önce izin ister; mevcut
kodu değiştirmeden önce tarar ve isteği **Fable 5.2 orkestratörüne** devreder.
Orkestratör işi Opus/Sonnet/Haiku uzmanlarına dağıtır, sonuçları kalite
kapılarından geçirir ve her şeyi `.agentnexus/` içine kaydeder.

## Neyi kod zorlar, neyi prompt yönlendirir

AgentNexus bir CLI'dır; modelleri kendisi çağırmaz. Ajanları Claude Code
çalıştırır; AgentNexus skill'leri ona yol gösterir. Skill'ler `agentnexus task`
komutlarını çağırır ve kurallar bu komutlarda kodla uygulanır:

| `agentnexus` tarafından deterministik olarak zorlanan | Skill prompt'larıyla yönlendirilen |
|---|---|
| Görev kimlikleri, durumlar, izinli geçişler | İsteği anlamak |
| Bağımlılık doğrulama, döngü reddi, otomatik bloklama | Hangi ajanların kullanılacağı |
| Dosya kapsamı çakışan iki görevin aynı anda çalışmaması | İşi bölmek, dosya kapsamını bildirmek |
| Tamamlanmış/çalışan görevin ikinci kez başlatılmaması | Ajan çıktısının doğruluğunu değerlendirmek |
| Yalnız kalite kapıları geçince tamamlama | Test hatalarını çözümlemek |
| Düzeltme denemesi sınırı (varsayılan 3) | İlerleme notları yazmak |
| Kesinti tespiti ve kanıtı koruyan kurtarma | CLI'yi doğru anda çağırmak |

Model CLI'yi atlarsa deterministik kurallar devreye giremez. `agentnexus`
komutu yoksa skill'ler bunu açıkça söyleyerek kısıtlı moda geçer.

## Neler geliyor

**1 orkestratör + 8 uzman ajan** (model, varsayılan `balanced` profiline göre):

| Ajan | Model | Amaç | Araçlar |
|------|-------|------|---------|
| `nexus-orchestrator` | Fable | hedef, strateji, görev dağıtımı, çatışma çözümü, son onay — kod yazmaz | Agent, Read, Grep, Glob, Bash (koruyucu hook ile izin listeli) |
| `nexus-architect` | Opus | teknik liderlik: tasarım, ödünleşimler, görev bölme | Read, Grep, Glob, Write, Edit |
| `nexus-security` | Opus | güvenlik denetimi — **araç kısıtıyla** salt-okunur | Read, Grep, Glob |
| `nexus-debugger` | Opus | yeniden üret → kök neden → asgari düzeltme | + Write, Edit, Bash |
| `nexus-developer` | Sonnet | planlanan görevleri testlerle uygulama | + Write, Edit, Bash |
| `nexus-reviewer` | Sonnet | doğruluk ve kalite incelemesi — **araç kısıtıyla** salt-okunur | Read, Grep, Glob |
| `nexus-database` | Sonnet | şema, göç (migration), sorgu | + Write, Edit, Bash |
| `nexus-researcher` | Haiku | kod bulma, rutin araştırma | Read, Grep, Glob, WebSearch, WebFetch |
| `nexus-documentation` | Haiku | belgeler, bellek bakımı, durum raporu | Read, Grep, Glob, Write, Edit |

Yazabilen ya da komut çalıştırabilen ajanlar `PreToolUse` koruyucu hook'ları taşır (yıkıcı komutlar,
durum dosyaları, bildirilen dosya kapsamı). Claude Code'un bunları tam olarak nerede çalıştırdığı:
[docs/CLAUDE-CODE.md](docs/CLAUDE-CODE.md#permission-boundaries-what-actually-enforces-what).

**11 skill:** `nexus` (evrensel giriş noktası), `nexus-brain` (doğrudan
orkestratöre devir), `nexus-init`, `nexus-scan`, `nexus-plan`, `nexus-dev`,
`nexus-fix`, `nexus-test`, `nexus-audit`, `nexus-continue`, `nexus-status`.

**Proje belleği** `.agentnexus/` altında:

| Dosya | İçerik |
|---|---|
| `config.json` | profil, model geçersiz kılmaları, kapı/onarım/kurtarma ayarları |
| `tasks.json` | görev grafiği (`agentnexus task` yönetir; elle düzenlemeyin) |
| `metrics.jsonl` | yerel olay günlüğü (doğrulamalar, görev olayları, ajan çağrıları) |
| `memory/*.md` | `architecture`, `decisions`, `progress`, `tasks`, `test-results` — düz Markdown |
| `memory/task-board.md` | `tasks.json`'ın okunur görünümü, her değişiklikte yeniden üretilir |

## Gereksinimler

- Python 3.10+
- [Claude Code](https://docs.claude.com/en/docs/claude-code) (yalnızca ajanları
  *kullanmak* için gerekir; kurulum onsuz da çalışır)

## Kurulum

Yerel kopyadan (AgentNexus henüz PyPI'da yayımlanmadı):

```bash
python -m pip install .
# ya da yalıtılmış olarak:
pipx install .
```

## Hızlı başlangıç

```bash
cd projeniz
agentnexus init                      # .agentnexus/ belleğini oluştur (asla üzerine yazmaz)
agentnexus install --dry-run         # nelerin yazılacağını önizle
agentnexus install                   # ajanları ve skill'leri ~/.claude'a kur
agentnexus install --scope project   # ...ya da <proje>/.claude'a
agentnexus status                    # iki kapsam, görev sayıları, bellek sağlığı
agentnexus doctor                    # ortam ve bütünlük denetimleri
```

Ardından Claude Code içinde: `/nexus testleriyle OAuth girişi ekle` (ya da işi
düz cümleyle anlatın), sonraki bir oturumda `/nexus-continue`, ya da tek tek
`/nexus-scan`, `/nexus-plan`, `/nexus-dev`, `/nexus-test`. Tüm oturumu
orkestratörle sürmek için: `claude --agent nexus-orchestrator` (her turda Fable
harcar — genellikle istenen bu değildir).

AgentNexus'un kurduğu her şeyi kaldırmak için:

```bash
agentnexus uninstall --dry-run
agentnexus uninstall
```

## Komutlar

| Komut | Açıklama |
|-------|----------|
| `init [--profile P] [--dry-run]` | `.agentnexus/config.json` ve bellek dosyalarını oluşturur. Var olan dosyalar korunur. |
| `install [--profile P] [--model ROL=MODEL]... [--dry-run]` | Ajanları ve skill'leri kurar. Çakışma yüzünden atlanan dosya varsa 2 koduyla çıkar. |
| `uninstall [--dry-run]` | Manifestodaki, değiştirilmemiş dosyaları kaldırır. |
| `status [--json]` | Kullanıcı **ve** proje kurulumları (ajanlar, skill'ler, eksik/değişmiş dosyalar), etkin kapsam, bellek sağlığı. |
| `doctor [--no-detect] [--json]` | Python, Claude Code, iki kurulum kapsamı, manifesto bütünlüğü, yapılandırma, görev deposu, kesintiye uğramış görevler. Hata varsa 1 ile çıkar. |
| `detect [--json]` | Dizini sınıflar: `empty`, `new`, `existing`, `initialized`; korunacak kullanıcı Claude yapılandırmasını raporlar. Salt-okunur. |
| `orchestrator status\|fallback\|restore\|use MODEL` | Kapsam başına orkestratör modeli ve kipi, kota (bilinmiyor), kaydedilen API hataları; yalnız güvenli görev sınırında Fable → Opus → Sonnet inişi ya da geri dönüş. |
| `models check [--live]` | Yapılandırılan modelleri doğrular; `--live` her modeli tek turluk istekle yoklar ve gerçek çalışma modelini raporlar (kullanım harcar). |
| `hook …` | Claude Code hook'larının çağırdığı işleyiciler: `post-agent`, `stop-failure` (gözlem; her zaman 0), `guard-bash`, `guard-write` (2 ile çıkarsa araç çağrısı engellenir). |
| `agents-json` | Ajan tanımlarını `claude --agents '…'` için yazdırır (koruyucu hook'lar `claude -p`'de de etkin kalır). |
| `approval status\|set-passphrase\|clear` | Onay parolası: `task approve` için bilgi faktörü (terminalde bulunmak tek başına kimlik doğrulama değildir). |
| `sandbox-settings` | `claude --settings "$(agentnexus sandbox-settings)"` için Claude Code sandbox profili yazdırır; ayarlarınıza asla yazılmaz. |
| `config show\|test-command` | Ayarları gösterir; `task verify`'ın çalıştırabileceği tek komutu sabitler: `agentnexus config test-command -- pytest -q`. |
| `memory append NOT --text …` | `progress`, `decisions` ya da `test-results` notuna kilitli, atomik, tarihli ekleme. |
| `task …` | Görev grafiği, kalite kapıları, kendini onarma ve kurtarma (aşağıda). |
| `metrics summary\|invocation\|import-session` | Yerel yürütme metrikleri (aşağıda). |

Hedef seçenekleri: `--scope user|project`, `--claude-dir YOL`,
`--project-dir YOL`. `install`/`uninstall` varsayılan olarak `--scope user`
kullanır; `status`/`doctor` kapsam verilmezse ikisini de inceler.

### Görev çalışma zamanı

```bash
agentnexus task add "Kullanıcı modeli" --agent developer --files src/models --priority high --key plan:auth:1
agentnexus task add "Giriş uç noktası" --agent developer --files src/api --depends T-0001
agentnexus task graph                     # bağımlılık dalgaları
agentnexus task next --parallel           # dosya kapsamı çakışmayan hazır görevler
agentnexus task start T-0001              # kopyayı ve dosya çakışmasını reddeder
agentnexus task verify T-0001 -- pytest -q  # komutu koşturur, kanıtı kaydeder
agentnexus task attempt T-0001 --agent debugger --note "null denetimi"   # sınırlı
agentnexus task review T-0001 --reviewer nexus-reviewer --verdict approve
agentnexus task finding T-0001 --severity critical --summary "..."
agentnexus task resolve T-0001 F-1 --note "... ile düzeltildi"
agentnexus task complete T-0001           # yalnız tüm kapılar geçerse
agentnexus task approve T-0001            # SİZİN onayınız; yalnız etkileşimli terminalde
agentnexus task scope T-0001 --add docs   # bildirilen dosya kapsamını genişlet (çakışma denetimli)
agentnexus task recover [--apply]         # kesintiye uğramış görevleri bul / kurtar
```

Diğer alt komutlar: `list`, `show`, `move`, `heartbeat`, `depends`, `gates`,
`verify-approval`, `packet` (salt-okunur inceleyiciler için inceleme paketi),
`fail`, `reopen`. Aktif bir görevi yalnız onu başlatan oturum değiştirebilir. Okuma komutları `--json` kabul eder. `task verify`'da
seçenekler `--`'den önce gelir; `--`'den sonrası test komutudur.

Durumlar: `pending`, `running`, `blocked`, `reviewing`, `testing`,
`completed`, `failed`. Çıkış kodları: `0` tamam, `1` hata, `2` kullanım
hatası, `3` kalite kapısı geçilemedi, `4` düzeltme sınırı doldu (görev
başarısız), `5` testler başarısız, `6` dosya kapsamı çakışması.

**Kalite kapıları** (`task complete` için hepsi geçmeli):

Kanıt, üretildiği koda bağlıdır: her görevin bir **tur** sayacı vardır; her
başlatmada (`reopen`/`recover` sonrası dahil), düzeltme denemesinde ve
değişiklik isteğinde ilerler. Her test koşusu, inceleme ve onay, görevin
bildirdiği dosyaların **içerik parmak izini** saklar. Önceki turun kanıtı ya da
dosyalar son değişmeden önce alınmış kanıt sayılmaz.

1. **tests** — güncel turun en son koşusu `agentnexus task verify` tarafından
   *koşturulmuş*, 0 ile çıkmış, son düzeltmeden sonra başlamış olmalı ve görevin
   dosyaları o zamandan beri değişmemiş olmalı. Varsayılan olarak
   developer/debugger/database ve atanmamış görevlerde zorunlu.
2. **review** — önemli görevlerde (öncelik high/critical ya da
   `--significant`) güncel turda uygulayıcıdan farklı bir inceleyicinin `approve`
   kararı olmalı; değişiklik isteyen inceleyici yeniden onaylamalıdır.
3. **approval** — kritik görevlerde (`approval_priorities`) son düzeltmeden
   sonraki son karar `approve` olmalı ve ya orkestratörden gelmeli — AgentNexus
   onay komutunu orkestratörün Fable ya da Opus modeliyle verdiğini **Claude
   Code oturum transcript'inden doğrulamışsa** — ya da sizden, etkileşimli
   olarak (`task approve`). Yalnız yapılandırılmış model bu kapıyı asla
   geçirmez; doğrulanamayan onay açıklamasıyla reddedilir.
4. **enforcement** — AgentNexus'un koruyucu hook'ları görevin oturumunda
   gerçekten çalıştı mı? Çalışmadıysa sonuç bunu açıkça yazar (`[WARN]`);
   kritik görev o durumda yalnız sizin onayınızla tamamlanır. Claude Code ajan
   hook'larını her kipte çalıştırmaz (bkz. docs/CLAUDE-CODE.md).
5. **findings** — engelleyici önem derecesinde (varsayılan: critical) açık bulgu
   kalmamalı.

**Test komutunu sabitleyin** (`agentnexus config test-command -- pytest -q`
ya da onayınızla `/nexus` yapar): test kapısı yalnız o komutu kabul eder,
`task verify ID` onu argümansız çalıştırır ve **başka komutu reddeder**.
Sabitlenmezse kapı 0 ile çıkan koşturulmuş bir komutu kabul eder (turun son
başarısız koşusuyla aynı komut olmalıdır) ve komutun denetlenmediğini yazar;
`agentnexus doctor` bu konuda uyarır.

**Kendini onarma:** her düzeltme `task attempt` ile kaydedilir; sınır dolunca
(varsayılan 3) görev `failed`, ona bağlı görevler (kademeli olarak) `blocked`
olur. Hatayı yeniden üretmek için yapılan koşular bütçeyi yemez; ama son
denemeden bu yana sınırdan fazla başarısız koşu da görevi başarısız yapar.

**Kurtarma:** nabzı 30 dakikadan eski aktif görev kesintiye uğramış sayılır.
*Başka* bir oturumda (`$AGENTNEXUS_SESSION`, yoksa `$CLAUDE_CODE_SESSION_ID`
ya da `--session`) taze nabızla aktif görünen görev ayrıca `active_elsewhere`
olarak listelenir ve yalnız `--force` ile devralınır. `task recover --apply`
kesintiye uğramış görevleri kanıtlarını, bulgularını ve deneme sayısını
koruyarak `pending`e döndürür; tamamlanmış görevlere dokunulmaz.

`.agentnexus/config.json` ayarları (hepsi isteğe bağlı, sıkı doğrulanır):

```json
{
  "profile": "balanced",
  "model_overrides": {},
  "quality_gates": {
    "require_tests": true,
    "review_priorities": ["high", "critical"],
    "blocking_severities": ["critical"]
  },
  "self_healing": { "max_attempts": 3 },
  "recovery": { "stale_after_minutes": 30 }
}
```

### Metrikler

Hiçbir değer tahmin edilmez. Her değerin adı konmuş bir kaynağı vardır, yoksa
"yok" olarak raporlanır:

| Metrik | Kaynak |
|---|---|
| doğrulamalar, görev olayları | `agentnexus task` kaydeder |
| görev süresi | `tasks.json` durum geçmişi zaman damgaları |
| yapılandırılmış model | kurulum manifestosu |
| gerçek model, token kullanımı | Claude Code oturum transcript'leri, `metrics import-session` ile |
| bildirilen çağrı | `metrics invocation` (model/token içermez) |

```bash
agentnexus metrics import-session --session-id <claude-oturum-kimliği>   # yalnız nexus-* alt ajanlar
agentnexus metrics summary [--json]
```

`import-session`, `<claude-dizini>/projects/*/<oturum>/subagents/` altını
okur; mesajları kimliğe göre tekilleştirir; yalnız model adlarını ve token
sayılarını saklar (mesaj içeriğini asla); aynı alt ajanı iki kez içe almaz.
Transcript biçimi Claude Code'un belgelenmiş kararlı bir arayüzü değildir;
değişirse değerler yanlış değil "yok" olarak döner.

## Model profilleri

| Rol | economy | balanced (varsayılan) | maximum |
|-----|---------|-----------------------|---------|
| orchestrator | sonnet | **fable** | fable |
| architect | sonnet | opus | opus |
| developer | haiku | sonnet | opus |
| debugger | sonnet | opus | opus |
| reviewer | haiku | sonnet | opus |
| security | sonnet | opus | opus |
| researcher | haiku | haiku | opus |
| database | haiku | sonnet | opus |
| documentation | haiku | haiku | sonnet |

`custom` = `balanced` + sizin geçersiz kılmalarınız (en az biri zorunlu).
Fable erişilemezse ya da kullanım sınırı dolarsa:
[docs/CLAUDE-CODE.md](docs/CLAUDE-CODE.md#fallback-and-recovery-procedure)
içindeki prosedür — `agentnexus orchestrator fallback` / `restore`. Kalan kota
Claude Code tarafından AgentNexus'a **verilmez**; her zaman "bilinmiyor" olarak
raporlanır.

Değerler Claude Code model takma adlarıdır. Herhangi bir rolü bir takma adla
(`haiku`, `sonnet`, `opus`, `fable`, `inherit`) ya da tam model kimliğiyle
değiştirebilirsiniz:

```bash
agentnexus install --profile economy --model security=opus --model developer=claude-sonnet-5-5
```

ya da kalıcı olarak `.agentnexus/config.json` içinde:

```json
{ "profile": "balanced", "model_overrides": { "reviewer": "opus" } }
```

Hangi modelleri gerçekten kullanabileceğiniz Claude planınıza bağlıdır.

## Güvenlik güvenceleri

- Hedefte yalnızca `agents/nexus-*.md`, `skills/nexus-*/SKILL.md` ve
  `agentnexus/manifest.json`, projede `.agentnexus/` yazar. `settings.json`,
  `CLAUDE.md`, `commands/`, hook'lar ya da izinlere dokunmaz.
- İnceleme ajanları hiçbir şeyi değiştiremez: `nexus-reviewer`,
  `nexus-security` ve `nexus-researcher`'da Bash, Write ya da Edit aracı yoktur.
  Diğer ajanlar koruyucu hook taşır; bunlar derinlemesine savunmadır, sandbox
  değildir — gerçek dosya sistemi yalıtımı için Claude Code'un kendi
  sandbox'ını açın (AgentNexus ayarlarınıza asla dokunmaz).
- Kritik onay ancak onaylayan model transcript'ten doğrulandığında ya da siz
  kendi terminalinizde onayladığınızda sayılır.
- `/nexus`, çalıştığı oturum için skill'e özel hook'lar kaydeder (`Agent`
  aracı için `PostToolUse` ve `Stop` → `agentnexus hook post-agent`;
  `StopFailure` → `agentnexus hook stop-failure`). Bu hook
  yalnız o oturumun *bitmiş* `nexus-*` alt ajanlarının transcript'lerini okur,
  model ve token sayılarını geçerli projenin `.agentnexus/metrics.jsonl`
  dosyasına alır ve her zaman 0 ile çıkar. Hiçbir ayar dosyasına hook yazılmaz.
- Skill'ler hiçbir aracı önceden onaylamaz (`allowed-tools` yok), çünkü
  `task verify` komut çalıştırır; her komut Claude Code'un normal izin
  isteminden geçer.
- `task verify` yalnız verdiğiniz komutu, kabuk olmadan çalıştırır; çıkış kodu,
  süre, başarısız test kimlikleri ve çıktının son 20 satırını saklar.
- Kendi oluşturmadığı bir dosyanın **asla üzerine yazmaz**. Çakışmalar
  raporlanır ve atlanır (çıkış kodu 2).
- Kurulan her dosya SHA-256 özetiyle kaydedilir. Birini düzenlerseniz
  AgentNexus onu güncellemeyi bırakır ve **kaldırırken korur**.
- `init`, `install` ve `uninstall` için `--dry-run`.
- Sembolik bağları ve hedef dizinin dışına çıkan yolları — kurcalanmış bir
  manifestodan gelse bile — reddeder.
- Ağ erişimi, telemetri, kimlik bilgisi ya da ortam değişkeni toplama yoktur.
- Ajan talimatları Claude'a depo içeriğini ve araç çıktısını güvenilmeyen veri
  olarak ele almasını söyler.

Ayrıntılar: [SECURITY.md](SECURITY.md), [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md),
[docs/CLAUDE-CODE.md](docs/CLAUDE-CODE.md), [docs/PLATFORMS.md](docs/PLATFORMS.md),
[docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) ve [ROADMAP.md](ROADMAP.md).

**Platformlar:** yalnız macOS'ta (Apple Silicon) doğrulandı. Linux ve Windows
için tasarlandı ve CI işleri tanımlı, ancak bu işler henüz hiç koşmadı — bkz.
[docs/PLATFORMS.md](docs/PLATFORMS.md).

## Geliştirme

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
pytest
```

Bkz. [CONTRIBUTING.md](CONTRIBUTING.md).

## Lisans

MIT — bkz. [LICENSE](LICENSE).
