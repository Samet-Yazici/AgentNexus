# AgentNexus

[English](README.md)

AgentNexus, yapay zekâ kodlama araçları için açık kaynaklı ve platformlar arası
bir orkestrasyon katmanıdır. Bir **uzman ajan ekibi**, bir dizi **iş akışı
skill'i** ve **proje başına kalıcı bellek** kurar; böylece her oturum bir
öncekinin öğrendiklerinden başlar.

> **Durum: v0.1.0 (alfa).** Uygulanmış tek sağlayıcı **Claude Code**'dur.
> Codex ve Gemini CLI planlanıyor; bugün seçilirlerse sessizce hiçbir şey
> yapmak yerine açık bir "uygulanmadı" hatası verilir.

## Neler geliyor

**8 uzman ajan** (`nexus-<rol>` adıyla kurulur):

| Ajan | Amaç | Araçlar |
|------|------|---------|
| `nexus-architect` | tasarım, ödünleşimler, görev bölme | Read, Grep, Glob, Write, Edit |
| `nexus-developer` | planlanan görevleri testlerle uygulama | + Bash |
| `nexus-debugger` | yeniden üret → kök neden → asgari düzeltme | + Bash |
| `nexus-reviewer` | doğruluk ve kalite incelemesi (salt-okunur) | Read, Grep, Glob, Bash |
| `nexus-security` | güvenlik denetimi (salt-okunur) | Read, Grep, Glob, Bash |
| `nexus-researcher` | kanıta dayalı teknik araştırma | Read, Grep, Glob, WebSearch, WebFetch |
| `nexus-database` | şema, göç (migration), sorgu | + Bash |
| `nexus-documentation` | koda uyan belgeler | Read, Grep, Glob, Write, Edit |

**9 skill:** `nexus-init`, `nexus-scan`, `nexus-plan`, `nexus-dev`,
`nexus-fix`, `nexus-test`, `nexus-audit`, `nexus-continue`, `nexus-status`.

**Proje belleği** `.agentnexus/memory/` altında: `architecture.md`,
`decisions.md`, `progress.md`, `tasks.md`, `test-results.md` — diff'lerde
incelenebilen düz Markdown.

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
agentnexus status                    # kurulu olanlar, görev sayıları
agentnexus doctor                    # ortam ve bütünlük denetimleri
```

Ardından Claude Code içinde: `/nexus-scan`, `/nexus-plan OAuth girişi ekle`,
`/nexus-dev`, `/nexus-test`, `/nexus-continue`.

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
| `doctor [--no-detect]` | Python, Claude Code, hedef dizin, manifesto bütünlüğü ve proje yapılandırmasını denetler. |
| `status [--json]` | Kurulum ve bellek durumunu gösterir. |

Hedef seçenekleri (install/uninstall/doctor/status):

- `--scope user` (varsayılan): `$CLAUDE_CONFIG_DIR` ya da `~/.claude`
- `--scope project`: `<proje>/.claude`
- `--claude-dir YOL`: açık dizin (ikisini de geçersiz kılar)
- `--project-dir YOL`: proje kökü (varsayılan: geçerli dizin)

## Model profilleri

| Rol | economy | balanced (varsayılan) | maximum |
|-----|---------|-----------------------|---------|
| architect | sonnet | opus | opus |
| developer | haiku | sonnet | opus |
| debugger | sonnet | sonnet | opus |
| reviewer | haiku | sonnet | opus |
| security | sonnet | opus | opus |
| researcher | haiku | sonnet | opus |
| database | haiku | sonnet | opus |
| documentation | haiku | haiku | sonnet |

Değerler Claude Code model takma adlarıdır. Herhangi bir rolü bir takma adla
(`haiku`, `sonnet`, `opus`, `inherit`) ya da tam model kimliğiyle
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

- Yalnızca `agents/nexus-*.md`, `skills/nexus-*/SKILL.md` ve
  `agentnexus/manifest.json` yazar. `settings.json`, `CLAUDE.md`, `commands/`
  ya da başka hiçbir dosyaya dokunmaz.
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

Ayrıntılar: [SECURITY.md](SECURITY.md) ve [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Geliştirme

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
pytest
```

Bkz. [CONTRIBUTING.md](CONTRIBUTING.md).

## Lisans

MIT — bkz. [LICENSE](LICENSE).
