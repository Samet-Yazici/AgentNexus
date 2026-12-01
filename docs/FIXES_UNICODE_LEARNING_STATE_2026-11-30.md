# Unicode kapsamları ve öğrenme hafızası düzeltmeleri

30 Kasım 2026. Taban `71a0ef8`, dal `feature/learning-engine`.
Önceki gizlilik ve test kanıtı düzeltmelerinin üzerine uygulanmıştır.

## Kapsam kimliği

Devir raporundaki Y03 için görev çakışma anahtarı NFC normalleştirmesi ve
case folding kullanır. Türkçe birleşik/ayrışık karakterler ve Hangul
eşdeğerleri iki paralel yazıcı görevi olarak başlatılamaz. Bu yaklaşım harf
duyarlı bir dosya sistemindeki bazı ayrı dosyaları da muhafazakâr biçimde
seri çalıştırabilir.

Çakışma eşitliği izin vermek için kullanılmaz. Write/Edit guard'ı ve scope
kapısı, birebir kapsam öneki veya dosya sisteminin doğruladığı aynı nesne
kimliğini ister. Böylece Linux'ta veya harf duyarlı macOS diskinde ayrı olan
`src/App.py` ve `src/app.py` yalnız case folding yüzünden izinli sayılmaz.
CLI kapıya görev worktree'sinin kökünü verir. Dosya sistemi bağlamı olmayan
saf API çağrısı alternatif yazımı varsaymaz; henüz var olmayan bir alias
doğrulanamıyorsa bildirilen yazım kullanılmalıdır.

Korunan dizin adlarının muhafazakâr taraması korunmuştur. Ancak gerçek proje
hafızasına ait olmayan büyük/küçük harf varyantı bir dizin, hafıza notu yazma
istisnasıyla görev kapsamından çıkamaz. Proje kimliği ve mevcut durum dizini
adlandırması değiştirilmemiştir; eski hafızanın adresi korunur.

## Yedekleme ve taşıma

Devir raporundaki Y06 için `state backup` artık öğrenme-only projelerde de
çalışır. Öğrenme günlüğünün tamamı, kural ve karar geçmişi, kesilmiş/bozuk
kuyruk dosyaları ve diğer yerel öğrenme verileri kopyalanır. Görev günlüğü
arşivleri de korunur. Kilit dosyaları yedeğin parçası değildir.

Taşıma sözleşmesi:

1. Projedeki konumdan bağımsız `state-location.lock` alınır; görev ve öğrenme
   veri kilitleri sabit sırada tutulur. Aynı sürümü kullanan yazıcılar etkin
   dizini bu kilitten sonra çözer.
2. Aktif görev varsa veya `AGENTNEXUS_STATE`/`AGENTNEXUS_STATE_DIR` konumu
   geçersiz kılıyorsa işlem açıklamayla reddedilir.
3. Kaynak yedeklenir. Veriler hedefte geçici dizine hazırlanır; içerik
   flush/fsync edilir; dosya modu ve standart metadata korunur.
4. Önceki hedef verisi arşivlenir; kilit inode'ları yerinde tutulur.
   Hazırlanmış veri yerleştirildikten sonra config atomik olarak yayımlanır.
5. Kaynak kopya silinmez. Kopyalama veya config yayımlama hatasında eski konum
   esas kalır. Yeniden deneme, etkin olmayan yarım hedefi de arşivler.

Taşıma öncesinde oluşturulmuş `LearningStore` nesnesi de güncel konumu takip
eder. Gidiş-dönüşte hedefte kalmış eski kurallar diriltilmez; disable kararı,
kural kimlikleri, zincir ve geçmiş kaynakla aynı şekilde taşınır. Yeni bir
model çağrısı, sağlayıcı veya bağımlılık eklenmemiştir.

## Regresyonlar ve doğrulama sınırı

`tests/test_unicode_learning_state.py` içinde 20 yeni parametrik vaka vardır.
İlk 14 vakadan 13'ü eski kodda başarısız olmuştu. Ek vakalar görev/öğrenme
yazıcılarının taşıma bitene kadar beklemesini, yedeğin açık bir öğrenme
transaction'ını beklemesini, kopya hatasında eski hedefin korunmasını,
legacy görev yedeğini ve özel dosya izinlerini sınar. Özel izin vakası da
düzeltmeden önce başarısız oldu. Son odaklı koşuda 20 vakanın tamamı geçti.

Önceki guard testi, tüm dosya sistemlerini harf duyarsız varsayıyordu.
Assertion kaldırılmadı: artık gerçek dizin kimliği aynıysa izin, farklıysa
ret bekliyor. Önceki gizlilik/test kanıtı regresyonları korunmuştur.

Son tam koşu: **867 başarılı, 27 atlanan canlı test, sıfır hata/başarısızlık**,
133,69 saniye. Önceki 847 deterministik vaka ve bu grubun 20 yeni vakası
başarılıdır. `git diff --check` ile Python 3.10 sözdizimi kontrolü de geçti.

```bash
AGENTNEXUS_LIVE=0 PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest -q -p no:cacheprovider
```

Tam test günlüğü, XML, kırmızı regresyon çıktıları ve bu tur öncesi/sonrası
hash'ler `validation-evidence/unicode-learning-state-2026-11-30/` altında
yereldir ve Git tarafından yok sayılır. Esas doğrulama dosyaları
`pytest-final.log`, `pytest-final.xml` ve `verification.json`'dır.

Çalıştırma ortamı macOS ARM64 / Python 3.13.9'dur. Windows ve Linux için
bu revizyonun çalıştırılmış olduğu iddia edilmez; platforma bağlı vakalar
gerçek dosya kimliğine göre karar vererek mevcut CI'da da çalışacaktır.
Bu kilitler framework yazıcıları içindir; kullanıcının dosyaya doğrudan
yazmasını engelleyen bir sandbox veya dağıtık dosya sistemi garantisi değildir.

Kullanıcı deposunda push, merge, release veya yayın yapılmadı. Canlı Claude
testi başlatılmadı. Önceki raporlar, `AGENTS.md`, `uv.lock`, ajanlar ve model
profilleri korunmuştur; değişiklikler yerelde ve commit edilmemiş durumdadır.
