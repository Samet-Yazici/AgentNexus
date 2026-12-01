<p align="center"><img src="docs/assets/agentnexus-banner.svg" alt="AgentNexus" width="960"></p>

<p align="center"><img alt="Version" src="https://img.shields.io/badge/version-0.4.0--rc.2-6366f1"> <img alt="Python" src="https://img.shields.io/badge/Python-3.10%2B-3776AB"> <img alt="License" src="https://img.shields.io/badge/license-MIT-green"> <img alt="Agents" src="https://img.shields.io/badge/agents-9-4338ca"> <img alt="Tests" src="https://img.shields.io/badge/validated%20tests-1070-green"></p>

# AgentNexus

[English](README.md)

AgentNexus, [Claude Code](https://docs.claude.com/en/docs/claude-code) için açık kaynaklı bir orkestrasyon katmanıdır.
Bir **uzman ajan** ekibi, bir dizi **iş akışı skill'i**, **proje başına
bellek** ve bir isteği planlanmış, yalıtılmış, test edilmiş ve bütünleştirilmiş
işe dönüştüren **deterministik bir görev çalışma zamanı** kurar.

> **Durum: v0.4.0-rc.2 - ön sürüm.** Claude Code tek sağlayıcıdır.
> Wheel veya Windows pilot ZIP dosyasını
> [GitHub sürümünden](https://github.com/Samet-Yazici/AgentNexus/releases/tag/v0.4.0-rc.2)
> indirin ya da sürümün depo kopyasından kurun. PyPI'da değildir. Önceki Claude
> Code referansı 2.1.332'dir; bu sürümde yeni canlı model doğrulaması yoktur.
> Çalıştırılmış platform kontrolleri: [docs/PLATFORMS.md](docs/PLATFORMS.md).

**rc.2 yenilikleri:** özel hafıza/checkpoint becerileri için ana oturum
kontrolü ayrıldı. `agentnexus extensions list --query design --limit 5 --json`
Claude Code becerilerini ve etkin plugin metadata'sını küçük bir katalogda
gösterir. Yazan uzmanlar uygun inline becerileri görev/kimlik kontrolüyle
çağırabilir; Fable ve inceleyicilerin araç sınırları korunur. MCP kaydı bağlantı
doğrulaması değildir. Ayrıntılar: [beceri uyumluluğu](docs/EXTENSIONS.md).

Bu sürümün gizlilik ve kanıt düzeltmeleri uzun öğrenme metnini saklamadan
reddeder, başarısız test kimliklerini maskeler ve eksik veya bayat içerik
kanıtının kapıyı geçmesini engeller. Ayrıntılar [değişiklik günlüğünde](CHANGELOG.md).

Kapsam/durum düzeltmeleri Unicode eşdeğer yolların paralel yazıcı
olmasını engeller; öğrenme geçmişini yedekleme ve konum taşıma sırasında korur.

İnceleme/izolasyon düzeltmeleri, salt okunur inceleyicinin gerçek
transcript kararını paketteki proje, tur ve fingerprint ile doğrular. İç içe
bağımsız projeler ajan komutlarından ve transcript aktarımından ayrılır.
Eski doğrulanmamış incelemeler için yeni paket/yanıt veya terminal onayınız gerekir.

Çıktı/öğrenme düzeltmeleri test çıktısının RAM kullanımını sınırlar;
iki akışın toplamı 128 MiB'ı aşarsa doğrulama durdurulur. Öğrenme notu kotası
yazma kilidi altında denetlenir; onay beklenirken değişen kural bağlamı etkinleşmez.

Kurulum/depolama düzeltmeleri kurulumları sıraya alır, değiştirilen
dosyaları kurtarma için korur. Öğrenme, bütün geçmiş kopyaları yüklemek yerine
artımlı kayıt ve arşivli checkpoint kullanır. Format 2 depolar güncel çalışma
zamanını gerektirir; uyumluluk ve saklama ayrıntıları [öğrenme belgesinde](docs/LEARNING.md).

**Bir kez kur, her yerde kullan:**

```bash
uv tool install .         # ya da: pipx install .   (depo kopyasından)
agentnexus install        # bir kez, ~/.claude içine
cd any/project && claude  # sonra: /nexus testleriyle OAuth girişi ekle
```

`/nexus` dizinin türünü algılar, proje belleği oluşturmadan önce sorar, mevcut
kodu değiştirmeden önce tarar ve isteği bir **Fable orkestratörüne** devreder;
orkestratör bir görev grafiği planlar ve işi Opus/Sonnet/Haiku uzmanlarına
dağıtır. Ardından her görev aynı deterministik yoldan geçer:

```
plan ──► begin ──► uzman çalışır ──► finish
          │         kendi git         │
          │         worktree'sinde    ├─ görevin işini commit et
          ├─ görev dalı + worktree    ├─ sabitlenmiş testleri koş
          ├─ temel test koşusu (fix)  ├─ gerçek fark üzerinde kalite kapıları
          └─ ajan için görev paketi   ├─ bütünleştir + gerekirse yeniden test et
                                      └─ tamamla; dalınızı ileri sar
                                         (commit edilmemiş değişikliklerin üzerine asla)
```

## Bir bakışta AgentNexus

![Dengeli profil ajan mimarisi](docs/assets/agentnexus-architecture.svg)

### Geliştirme akışı

```mermaid
flowchart TD
 A[İstek / nexus] --> B[Plan ve görev grafiği]
 B --> C[Uzman ajanlar ve görev çalışma alanları]
 C --> D[Test ve kalite kapıları]
 D -->|Başarısız| E[Sınırlı düzeltme]
 E --> D
 D -->|Başarılı| F[Bütünleştirme]
 F --> G[Proje belleği ve rapor]
```

### Ölçülen performans

![Performans karşılaştırması](docs/assets/agentnexus-benchmarks.svg)

Sekiz senaryo, her biri tek koşu; bazı ölçümler son düzeltmelerden öncedir. API eşdeğeri maliyet 5,42 USD → 2,88 USD; süre 878 → 429 saniye. Geçmiş v0.3.0 tabanı: 674 otomatik test ve 23/23 CI işi (7d32c00). Güncel sürüm macOS üzerinde 1070 deterministik testi geçti; güncel CI sonuçları platform belgesindedir. Geçmişteki 25 canlı test farklı kod revizyonlarında geçti.

| Platform | Geçmiş v0.3.0 CI | Geçmiş canlı Claude Code |
|---|---|---|
| macOS Apple Silicon | Geçti | Doğrulandı |
| macOS Intel | Geçti | Doğrulanmadı |
| Windows / Linux | Geçti | Doğrulanmadı |
| macOS Desktop | — | Kısmen doğrulandı; düzeltmeler yeniden denenmedi |

[Platform ayrıntıları](docs/PLATFORMS.md) · [Güvenlik sınırları](SECURITY.md)

## Neyi kod zorlar, neyi istem yönlendirir

AgentNexus bir CLI'dır; modelleri çağırmaz. Ajanları, AgentNexus istemlerinin
(prompt) yönlendirmesiyle Claude Code çalıştırır. İstemler `agentnexus`
komutlarını çağırır ve kuralları bu komutlar kodla uygular:

| `agentnexus` tarafından deterministik olarak zorlanan | İstemlerle yönlendirilen |
|---|---|
| Görev durumları, bağımlılıklar, döngü reddi, otomatik engelleme | İsteği anlamak |
| Görev başına bir git worktree ve dal; bildirdiği dosyalar çakışan iki görev aynı anda çalışmaz | Hangi ajanların kullanılacağını seçmek |
| Görev ve tur başına tek yazan ajan (ajan kimliği Claude Code'un hook girdisinden gelir) | İşi bölmek ve dosyaları bildirmek |
| Kanıt görevin commit'ine bağlıdır; bayat kanıt sayılmaz | Bir sonucun iyi olup olmadığına karar vermek |
| **Gerçek fark** üzerinde kapsam denetimi (kabuk komutlarıyla yapılan değişiklikleri de görür) | Test hatalarını çözümlemek |
| Testler: AgentNexus tarafından sabitlenmiş komutla çalıştırılır; bütünleşen sonuç farklıysa onun üzerinde yeniden koşulur | Kodu incelemek |
| Hata düzeltmeleri: geçen koşudan önce başarısız bir koşu olmalıdır | |
| Var olan test dosyalarını değiştiren görev bağımsız inceleme gerektirir | |
| Sınırlı kendini onarma (varsayılan 3 deneme), kesinti tespiti, kurtarma | |
| Dalınız yalnızca ileri sarma (fast-forward) ile ilerler; commit edilmemiş değişikliklerin üzerine asla yazılmaz | |

Bir model CLI'yı atlarsa kurallar uygulanamaz. Koruyucu hook'lar ve kalite
kapıları bunu görünür kılar; imkânsız kılmaz (bkz. [SECURITY.md](SECURITY.md)).

## Neler geliyor

**1 orkestratör + 8 uzman** (varsayılan `balanced` profilinin modelleri):

| Ajan | Model | Amaç | Araçlar |
|-------|-------|---------|-------|
| `nexus-orchestrator` | Fable | hedefler, strateji, görev dağıtımı, çatışma çözümü, son onay — asla kod yazmaz | Agent, Bash (koruyucu hook ile izin listeli) |
| `nexus-architect` | Opus | teknik lider: tasarım, ödünleşimler, görev kırılımı | Read, Grep, Glob, Write, Edit |
| `nexus-security` | Opus | güvenlik incelemesi — **araç kısıtıyla** salt okunur | Read, Grep, Glob |
| `nexus-debugger` | Opus | yeniden üret → kök neden → asgari düzeltme | + Write, Edit, Bash |
| `nexus-developer` | Sonnet | planlanan görevleri testleriyle uygulamak | + Write, Edit, Bash |
| `nexus-reviewer` | Sonnet | doğruluk ve kalite incelemesi — **araç kısıtıyla** salt okunur | Read, Grep, Glob |
| `nexus-database` | Sonnet | şemalar, geçişler (migration), sorgular | + Write, Edit, Bash |
| `nexus-researcher` | Haiku | kod bulma, rutin araştırma | Read, Grep, Glob, WebSearch, WebFetch |
| `nexus-documentation` | Haiku | belgeler, proje belleği notları | Read, Grep, Glob, Write, Edit |

Orkestratör ucuz olacak şekilde tasarlanmıştır: yalnızca ihtiyaç duyduğu iki
araca, sabitlenmiş bir akıl yürütme eforuna, toplu komutlara (tek çağrı bir
görev grubunu başlatır, tek çağrı bitirir) ve tek satırlık devir istemlerine
sahiptir — her görev, ajanının ihtiyaç duyduğu her şeyi içeren bir *paket
dosyası* alır.

**11 skill:** `nexus` (evrensel giriş noktası), `nexus-brain`, `nexus-init`,
`nexus-scan`, `nexus-plan`, `nexus-dev`, `nexus-fix`, `nexus-test`,
`nexus-audit`, `nexus-continue`, `nexus-status`.

**Her şey nerede durur**

| Konum | İçerik |
|---|---|
| `<project>/.agentnexus/config.json` | profil, model geçersiz kılmaları, kapı / çalışma alanı / bütünleştirme ayarları |
| `<project>/.agentnexus/memory/*.md` | `architecture` (gerçek proje yerleşiminden ve tamamlanan görevlerden üretilen bir bölümle), `decisions`, `progress` ve `test-results` (ikisi de her tamamlanmada / her test koşusunda CLI tarafından yazılır), üretilen `task-board` |
| `<project>/.agentnexus/packets/`, `reviews/` | görev paketleri ve inceleme paketleri (üretilir) |
| `<project>/.agentnexus/worktrees/<task>/` | görev çalışma alanları (git worktree'leri; kendi kendini yok sayan dizin) |
| `~/.agentnexus/projects/<id>/` | **görev durumu**: anlık görüntü `tasks.json`, yalnızca eklenen `journal.jsonl`, metrikler, koruyucu izi, yedekler |

Görev durumu bilerek projenin dışında tutulur: görev worktree'leri proje
ağacının kopyalarıdır ve ağacın içindeki durum her kopyada bir kez daha var
olurdu. Konumu görmek için `agentnexus state show`, bir kopya almak için
`state export` kullanın; durumu bunun yerine `.agentnexus/` içinde tutmak için
— örneğin bir sandbox ev dizininize yazmayı yasakladığında — `state location
project` komutunu (kendi terminalinizde) çalıştırın.

## Gereksinimler

- Python 3.10+, çalışma zamanı bağımlılığı yok.
- Görev çalışma alanları için `git` (isteğe bağlı: git deposu yoksa görevler
  doğrudan proje dizininde çalışır ve bu bildirilir).
- Ajanları *kullanmak* için Claude Code. `agentnexus` komutu Claude Code içinde
  `PATH` üzerinde olmalıdır.

## Kurulum

```bash
uv tool install .          # yalıtılmış kurulum, `agentnexus` komutunu PATH'e koyar
# ya da: pipx install .   /   python -m pip install .
agentnexus install         # ajanlar + skill'ler ~/.claude içine (nexus-* ad alanıyla)
agentnexus doctor          # ortam, kurulum, durum ve çalışma alanı denetimleri
```

`agentnexus install --scope project` bunun yerine `<project>/.claude` içine
kurar. Proje kapsamındaki ajanların koruyucu hook'ları `claude -p` içinde
**çalışmaz**; kullanıcı kapsamını tercih edin.

## Hızlı başlangıç

Claude Code içinde, herhangi bir dizinde:

```
/nexus testleri olan küçük bir komut satırı yapılacaklar uygulaması yaz
/nexus test paketi başarısız oluyor — nedenini bul ve düzelt
/nexus-continue
```

Boş bir dizinde `/nexus`, proje belleği ve bir git deposu oluşturup
oluşturamayacağını sorar. Mevcut bir depoda doğrulanmış iş önce
`agentnexus/integration` dalına iner; ardından `/nexus` bunu dalınıza uygulayıp
uygulamayacağını sorar (`agentnexus integrate --apply`, yalnızca ileri sarma).
Otomatik uygulamak için: `agentnexus config set integration.apply auto`.

## Komutlar

| Komut | Açıklama |
|---------|-------------|
| `init [--git] [--profile P]` | `.agentnexus/` dizinini oluşturur (asla üzerine yazmaz). `--git`: depo yoksa bir depo da oluşturur. Claude masaüstü uygulamasının geçici çalışma dizininde `--allow-temporary` verilmeden çalışmaz. |
| `install` / `uninstall` | Ad alanlı ajanları ve skill'leri kurar ya da kaldırır. `--dry-run` planı gösterir. |
| `status`, `doctor` | Kurulumlar, proje belleği, görev durumu, çalışma alanı kipi, bütünlük denetimleri. |
| `brief` | Tek bir özlü anlık görüntü: sabitlenmiş testler, çalışma alanı kipi, kesintiye uğramış / aktif / hazır görevler. |
| `task …` | Görev grafiği ve yaşam döngüsü (aşağıda). |
| `integrate [--apply]` | Dalınızı bekleyen bütünleşmiş iş; `--apply` ileri sarar. |
| `workspace list\|prune` | Görev çalışma alanları; `prune` tamamlanmış görevlerin temiz olanlarını kaldırır. |
| `state show\|check\|repair\|backup\|export\|migrate\|location` | Görev durumunun nerede durduğu; doğrulama, onarma, yedekleme, dışa aktarma, v0.2.x'ten taşıma, konum değiştirme. |
| `config show\|test-command\|set` | Ayarlar; test kapısının kabul ettiği tek komutu sabitler; `integration.apply`, `workspace.mode`, `workspace.cleanup` değerlerini değiştirir. |
| `memory append NOTE --text …` | `progress`, `decisions` ya da `test-results` notuna kilitli, atomik, tarihli ekleme. |
| `orchestrator status\|fallback\|restore\|use` | Orkestratör modeli; güvenli bir görev sınırında Fable → Opus → Sonnet adımı ve geri dönüş. |
| `models check [--live]` | Yapılandırılmış modelleri doğrular; `--live` hesabı yoklar. |
| `metrics summary\|import-session` | Ajan başına model çağrısı, girdi / çıktı / önbellek-okuma / önbellek-yazma token'ları ve ajan süresi; Claude Code oturum verisinden okunur, hiçbir şey tahmin edilmez, maliyet ve kota "bilinmiyor" olarak yazılır. |
| `approval …`, `task approve` | Kendi onayınız, kendi terminalinizde. |
| `learn status\|list\|show\|inspect\|approve\|reject\|disable\|rollback\|add\|export\|doctor` | *(yayımlanmadı)* Projenin kendi görevlerinden ve sizin düzeltmelerinizden öğrendikleri ile bunlar hakkındaki kararlarınız — bkz. [docs/LEARNING.md](docs/LEARNING.md). |
| `sandbox-settings` | AgentNexus ile çalışan bir Claude Code sandbox profilini yazdırır (asla bir dosyaya yazmaz). |
| `detect`, `agents-json`, `hook …` | Dizin sınıflandırması; `claude --agents` için ajan tanımları; hook işleyicileri. |

### Görev yaşam döngüsü

```bash
agentnexus task add "Add user model" --agent developer --files src/models --files tests/test_models.py --key plan:auth:1
agentnexus task add "Fix token expiry" --agent debugger --kind fix --files src/auth --files tests/test_auth.py
agentnexus task add "Handle empty input" --agent developer --files src/cli.py --fixes T-0001:F-2   # tamamlanınca o bulguyu kapatır
agentnexus task begin                 # çakışmasız hazır grubu başlat: çalışma alanları, temel koşu, paketler
agentnexus task finish T-0001 T-0002  # commit, test, kapılar, bütünleştirme, tamamlama
agentnexus integrate --apply          # dalınızı ileri sar (integration.apply=auto değilse)
```

`task` çıkış kodları: `0` tamam · `1` hata · `2` kullanım · `3` kalite kapısı
başarısız · `4` düzeltme sınırına ulaşıldı (görev başarısız) · `5` testler
başarısız · `6` çalışan bir görevle dosya çakışması · `7` bu arada bütünleşmiş
işle birleştirme çakışması.

Diğer alt komutlar: `list`, `show`, `next`, `graph`, `start`, `verify`,
`complete`, `attempt`, `review`, `finding`, `resolve`, `scope`, `sync`,
`waive`, `packet`, `gates`, `move`, `heartbeat`, `depends`, `fail`, `reopen`,
`recover`, `approve`, `verify-approval`.

**Kalite kapıları** — bir görev tamamlanmadan önce hepsi geçmelidir:

| Kapı | Kural |
|---|---|
| scope | görev dalında değişen her yol bildirilen dosyaların içindedir (yalnızca görev çalışma alanlarında) |
| tests | en son koşu AgentNexus tarafından sabitlenmiş komutla çalıştırılmış ve geçmiştir; içerik o zamandan beri değişmemiştir |
| reproduction | hata düzeltmeleri (`--kind fix`): geçen koşudan önce aynı komutun başarısız bir koşusu kaydedilmiştir; kritik olmayan bir görev bunun neden imkânsız olduğunu kaydedebilir (`task waive`) |
| review | öncelik high/critical, `--significant` **ya da var olan bir test dosyasındaki herhangi bir değişiklik**: bağımsız bir inceleyici bu turu onaylamıştır |
| approval | kritik görevler: onaylayan modeli oturum transcript'inden doğrulanmış (Fable/Opus) orkestratör onayı ya da kendi terminalinizde sizin onayınız |
| enforcement | AgentNexus'un koruyucu hook'ları görevin oturumunda gözlendi mi? Gözlenmediyse bunu söyler; kritik görevler o zaman sizin onayınızı gerektirir |
| findings | engelleyici önem derecesinde açık bulgu yoktur |

Kanıt içeriğe bağlıdır: görev çalışma alanında görev commit'inin git ağacına,
aksi hâlde bildirilen dosyaların özetine (hash). Başka bir içerik üzerinde
yapılmış koşu sayılmaz; içerik değişmediyse geçmiş bir koşu da yinelenmez.

**Test komutunu sabitleyin** (`agentnexus config test-command -- pytest -q`; ya
da siz onayladıktan sonra bunu `/nexus` yapsın). Ajanlar onu sabitleyemez ve
değiştiremez.

`.agentnexus/config.json` içindeki ayarlar (hepsi isteğe bağlıdır, sıkı biçimde
doğrulanır):

```json
{
  "profile": "balanced",
  "quality_gates": {
    "test_command": ["pytest", "-q"],
    "require_reproduction_for_fixes": true,
    "review_when_tests_change": true
  },
  "self_healing": { "max_attempts": 3 },
  "workspace": { "mode": "auto", "link": ["node_modules"], "cleanup": "on-complete" },
  "integration": { "apply": "manual" },
  "state": { "location": "user" }
}
```

`workspace.link`, her görev çalışma alanına bağlanacak izlenmeyen yolları
(bağımlılık dizinlerini) listeler.

## Model profilleri

| Rol | economy | balanced (varsayılan) | maximum |
|------|---------|--------------------|---------|
| orchestrator | sonnet | **fable** | fable |
| architect | sonnet | opus | opus |
| developer | haiku | sonnet | opus |
| debugger | sonnet | opus | opus |
| reviewer | haiku | sonnet | opus |
| security | sonnet | opus | opus |
| researcher | haiku | haiku | opus |
| database | haiku | sonnet | opus |
| documentation | haiku | haiku | sonnet |

`custom` = `balanced` artı sizin geçersiz kılmalarınız: `agentnexus install --model
security=opus`. Fable kullanılamıyorsa ya da kullanım sınırına ulaşıldıysa:
`agentnexus orchestrator fallback` / `restore`
([prosedür](docs/CLAUDE-CODE.md#fallback-and-recovery-procedure)). Kalan kota
AgentNexus'a açılmaz ve her zaman bilinmiyor olarak raporlanır; çalışma zamanı
modeli yalnızca Claude Code'un çıktısından okunduğunda raporlanır.

## Güvenlik — neyin sözü verilir, neyin verilmez

- Claude Code dizinine yalnızca `agents/nexus-*.md`, `skills/nexus*/SKILL.md`
  ve `agentnexus/manifest.json` dosyalarını kurar. `settings.json`,
  `CLAUDE.md`, izinler ya da sizin kendi ajan ve skill'lerinize asla dokunmaz;
  kendi oluşturmadığı bir dosyanın üzerine asla yazmaz.
- **Commit edilmemiş işinizin üzerine asla yazılmaz, işiniz asla atılmaz.**
  Görev çalışma alanları commit'lerden oluşturulur; dosyalarında commit
  edilmemiş değişiklik bulunan bir görev bunun yerine proje dizininde çalışır
  ve bunu söyler; dalınız yalnızca `git merge --ff-only` ile güncellenir.
- AgentNexus, `agentnexus/*` dallarına kendi kimliğiyle
  (`AgentNexus <agentnexus@users.noreply.invalid>`), sizin git hook'larınız
  olmadan ve imzasız commit atar.
- İnceleme ajanlarında Bash, Write ya da Edit aracı yoktur. Yazan ajanlar
  koruyucu hook taşır (bildirilen dosyalar, durum dosyaları, yıkıcı komutlar,
  kendi çalışma alanları).
- **Ya sandbox ya çalışma alanı, ikisi birden değil:** Claude Code'un sandbox'ı
  `.git/worktrees/` altına yazmayı yasaklar; sandbox'lı oturumda görevler
  (v0.2.x'teki gibi) proje dizininde çalışır ve rapor bunu söyler.
- **Sözü verilmeyen:** görev çalışma alanları ve koruyucu hook'lar bir güvenlik
  sandbox'ı değil, *eşgüdümdür*. Bir ajanın kabuğu çalışma alanının dışına
  yazabilir ve AgentNexus durumunu değiştirebilir. Dosya sistemi düzeyinde
  sınırlama için Claude Code'un kendi sandbox'ını kullanın (yerel Windows'ta
  yoktur); `agentnexus sandbox-settings` bir profil yazdırır. AgentNexus
  ayarlarınızı asla değiştirmez. Ayrıntılar ve bilinen sınırların tam listesi:
  [SECURITY.md](SECURITY.md).
- Ağ erişimi yok, telemetri yok.

Daha fazlası: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) ·
[docs/CLAUDE-CODE.md](docs/CLAUDE-CODE.md) ·
[docs/PLATFORMS.md](docs/PLATFORMS.md) ·
[docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) · [ROADMAP.md](ROADMAP.md) ·
[CHANGELOG.md](CHANGELOG.md)

## v0.2.x'ten yükseltme

`agentnexus install` komutunu çalıştırın (ajanları ve skill'leri günceller;
sizin düzenlemeleriniz korunur). `.agentnexus/tasks.json` içindeki görev durumu
ilk görev komutuyla ya da açıkça `agentnexus state migrate` ile taşınır:
doğrulanır, yedeklenir ve eski dosyalar `.agentnexus/legacy/` altına alınır —
hiçbir şey silinmez.

## Geliştirme

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
pytest                      # deterministik test paketi; canlı Claude Code testleri isteğe bağlıdır
python benchmarks/bench_cli.py "$(command -v agentnexus)"
```

Bkz. [CONTRIBUTING.md](CONTRIBUTING.md).

## Lisans

MIT — bkz. [LICENSE](LICENSE).
