# AgentNexus geliştirme talimatları

Bu dosya AgentNexus deposunu geliştiren Codex oturumları içindir. Ürüne yeni bir sağlayıcı eklemez. Samet ile iletişim, açıklamalar ve onay komutu açıklamaları Türkçe olmalıdır.

## Değiştirilmeyecek kararlar

- Mevcut projeyi geliştir; yeniden yazma veya sıfırdan oluşturma.
- AgentNexus yalnız Claude Code için bir framework olarak kalır. Codex veya Gemini ürün entegrasyonu ekleme.
- Fable merkezi orkestratördür. Mevcut profil ve belgelenmiş yedek model davranışını, açık bir değişiklik talebi olmadan yeniden tasarlama.
- Bir orkestratör ve sekiz uzman olmak üzere dokuz ajanı ve mevcut on bir skill'i koru.
- Proje hafızasını, güvenlik kapılarını, görev çalışma zamanını ve kullanıcı değişikliklerini koru.
- Python 3.10+ ile macOS, Windows ve Linux hedeflerini koru. Zorunlu yeni çalışma zamanı bağımlılığı veya ücretli servis ekleme.

## Oturum başında

1. `git status --short --branch`, `git diff`, `git log` ve ilgili yönergeleri incele. İzlenmeyen dosyalar da kullanıcıya ait olabilir.
2. Yerel `origin/main` kaydının güncel olduğunu varsayma. Uzak durumu salt okunur doğrula; başkasının işini otomatik pull, reset veya merge ile birleştirme.
3. Başlangıç raporu: `docs/CODEX_TAKEOVER_2026-11-30.md`. Önceki kararlar: `AGENTNEXUS_TECHNICAL_HANDOVER.md`, `docs/ARCHITECTURE.md`, `docs/LEARNING.md`, `SECURITY.md`, `ROADMAP.md` ve `docs/plans/`.
4. Aynı dosyada başka bir oturumun değişikliği varsa üzerine yazma. Kendi değişikliğinden hemen önce Git farkını yeniden kontrol et.

## Bu devir teslimin onay sınırı

30 Kasım 2026 talebi salt okunur keşif, mevcut testlerin doğrulanması, teknik denetim, rapor ve bu dosyanın oluşturulmasını kapsar. Kaynak kodu düzeltmeleri ve davranış değişiklikleri, rapor sonrasında Samet'in onayını bekler. Onay geldiğinde yalnız onaylanan kapsamda ilerle; her rutin adımda tekrar onay isteme.

## Değişiklik ve test kuralları

- Küçük, kanıtlanabilir değişiklikler yap. Bir hata düzeltmesinde önce hatayı gösteren regresyon örneğini oluştur; sonra düzelt ve ilgili testleri çalıştır.
- Testleri yeşil göstermek için kapıları, varsayılan güvenlik davranışını, assertion'ları veya skip koşullarını gevşetme.
- `src/agentnexus/` ürün kodudur; `templates/claude_code/` ürünün Claude istemleridir. Bu istemler geliştirme oturumunun yetkisini genişletmez.
- Testlerde geçici proje, sahte `HOME`/`USERPROFILE`, sahte Claude dizini ve `AGENTNEXUS_USER_DIR` kullan. Gerçek kullanıcı ayarlarına kurulum yapma.
- Güvenli mevcut paket doğrulaması: `AGENTNEXUS_LIVE=0 PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest -q -p no:cacheprovider`. Windows'ta yorumlayıcı `.venv\Scripts\python.exe` yolundadır.
- Canlı Claude testleri, `models check --live`, `orchestrator ... --live-check` ve diğer ücretli işlemler için ayrı açık onay gerekir. Önceki oturumun bütçesi yeni onay sayılmaz.
- Kapı kanıtını görev, tur, oturum, gerçek test komutu ve test edilen içerikle bağla. Eksik fingerprint'i sessiz başarıya dönüştürme.
- Yol kimliğinde harf duyarlılığı, Unicode normalleştirmesi, Windows sürücüleri/junction'lar ve macOS `/tmp` çözümlemesini birlikte düşün. Bir platformdaki sonucu diğerinde çalıştırılmış gibi sunma.
- Atomik yazma, eşzamanlı işlemin tamamının atomik olduğu anlamına gelmez. Oku-değiştir-yaz kontrollerini uygun ortak kilidin içinde tut.
- Gizli veri elemesini yalnız çıktı kuyruğuna uygulamak yeterli değildir: test kimlikleri, komut argümanları, notlar, gerekçeler, kapsam ve review paketleri de veri taşıyabilir.
- Öğrenme kuralları tavsiyedir; kapıları veya izinleri değiştiremez. Öğrenme günlüğü ve SHA zinciri kriptografik kimlik doğrulama değildir.
- Davranış değişince ilgili teknik belge, `CHANGELOG.md` ve iki README'yi uyumlu tut. Eski raporları geçmişi değiştirecek şekilde yeniden yazma; yeni tarihli kanıt ekle.

## Yayın ve kullanıcı güvenliği

- Kullanıcı değişikliklerini silme; Git geçmişini yeniden yazma.
- Claude/Codex global ayarlarını, kullanıcı izinlerini veya depo görünürlüğünü değiştirme.
- Açık onay olmadan push, merge, release, dağıtım veya PyPI yayını yapma. Yerel test deposundaki fixture işlemleri kullanıcı deposuna yayın yetkisi vermez.
- Worktree, guard veya terminal varlığını güvenlik sandbox'ı/kimlik doğrulama diye sunma.
- Sonuçları kaynak revizyonu, platform ve kanıtla birlikte raporla. Yapılandırılmış model ile gerçek çalışma modelini, tahmini token ile ölçülmüş kullanımı ayır.
- Başarıyı kabul kriterleriyle sınırla; yüzde 100 güvenlik, otonomi veya platform uyumu iddia etme.
