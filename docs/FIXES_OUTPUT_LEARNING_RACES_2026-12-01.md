# Test çıktısı belleği ve öğrenme yarışları

1 Aralık 2026. Taban `71a0ef8de8554ed642371eaa710881f3d97bae6a`, dal
`feature/learning-engine`. Önceki gizlilik, test kanıtı, Unicode, durum taşıma
ve bağımsız inceleme düzeltmeleri korunmuştur. Değişiklikler commit edilmemiştir.

## O03: Test çıktısını sınırlı bellekle işleme

`verify.py:250` artık test komutunun stdout/stderr içeriğini `communicate()`
ile bütünüyle toplamaz. İki okuyucu boruları eşzamanlı boşaltır; UTF-8 ve CRLF
çözümlemesi parçalar arasında sürdürülür. Zaman aşımı, kota ve okuyucu hataları
süreç ağacını sonlandırır; başarılı executed kanıtı döndürmez. Temizlik de test
sürecinin kalan çıktısını biriktirmeden bekler. Mevcut POSIX süreç grubu ve
Windows taskkill yaklaşımı korunur.

Sınırlar:

| Veri | Sınır / davranış |
|---|---|
| Okuma parçası | Akış başına 8.192 bayt |
| Ham toplam çıktı | stdout + stderr için 128 MiB; aşılırsa doğrulama hatası |
| Tek satır | 16.384 çözülmüş karakter; aşan satır yerine açıklama |
| Ayrıştırılmış test kimliği | En çok 512 karakter; aşan kimlik kesilerek başka test gibi saklanmaz |
| Kimlik listesi | En çok 50 benzersiz kimlik, stdout-sonra-stderr sırası |
| Kalıcı kuyruk | En çok 20 satır ve 3.000 karakter |

`_PemFilter` (`verify.py:106`) özel anahtarın başlığı/gövdesi farklı parça veya
satırlarda olsa da gövdeyi bellekte biriktirmeden eler. Diğer yaygın gizli veri
kalıpları satır kesilmeden önce maskelenir; çok satırlı credential değerleri
için devam durumu taşınır. stdout sonunda başlayan bir gizli değer stderr'e
taşmış olabilecekse stderr kanıtı ihtiyatlı biçimde elenir. Kamuya açık PEM
sertifikası özel anahtar sanılmaz. Ham çıktı geçici dosyaya yazılmaz.

`_OutputCapture` (`verify.py:168`) yalnız sınırlı satır/kuyruk/kimlikleri tutar.
Tek kayıtlık satır önbelleği, önceki gizli veri durumunu da anahtarına katar;
tarihçeyle büyümez. İlk uygulama milyonlarca kısa satırda CPU maliyeti yüzünden
30 saniyelik test sınırına takıldı. Sınır artırılmadı; bu önbellekle aynı test
geçti. `output_bytes` okunan ham baytı, `output_limited` elenen satır/kimlik
veya belirsiz gizli veri devamını kayda geçirir. Bu, test başarısı uydurmak
veya kalite kapısını gevşetmek için kullanılmaz.

### Yerel bellek ölçümü

Aynı tür tek uzun satır çıktısı için `tracemalloc` tepe tahsisi:

| Ham stdout | Devir ölçümü (bayt) | Düzeltme sonrası (bayt) |
|---|---:|---:|
| 1 MiB | 3.153.153 | 108.411 |
| 16 MiB | 50.357.795 | 107.876 |
| 64 MiB | Ölçülmedi | 107.612 |

Bu ölçüm doğrulayıcının izlenen Python tahsisidir; tüm süreç RSS'i veya test
alt sürecinin belleği değildir. Uzun satır artık kuyrukta bir parça halinde
saklanmak yerine 47 karakterlik eleme açıklamasıyla temsil edilir. Normal
çıktı, UTF-8, başarısız test kimlikleri ve gizli veri elemesi ayrı regresyonlarla
sınanır. 1/16/64 MiB uzun satır ve 1/16 MiB çok kısa satır testleri için kabul
eşiği 8 MiB Python tepe tahsisidir; hepsi geçti.

Bu düzeltme test komutu çıktısını kapsar. Devir raporunda ayrıca belirtilen
Git diff üretiminin ve O07 öğrenme günlüğü yeniden oynatımının bellek maliyeti
ayrı performans işleridir; bütün uygulamanın belleği sabitlenmiş sayılmaz.

## O05: Not ve onay işlemlerinin tutarlılığı

`cli_learn.py:255` aktif görev durumunu, güncel dosya kapsamını ve üç not
kotasını artık öğrenme transaction'ı içinde okur. Bu transaction, görev
yazıcıları ve durum taşımanın da kullandığı konumdan bağımsız proje kilidini
tutar. Kontrol ile ekleme arasında görev kurtarılamaz, kapsam değiştirilemez
ve başka bir not kotayı sessizce tüketemez. Sayım aynı kilitli Book üzerinden
yapılır; ikinci bir kilitsiz load yoktur.

Gerçek 20 paralel CLI süreciyle, işlem öncesinde hepsinin beklediği kontrollü
bir yarış üretildi: mevcut üç not kotasını yalnız üç istek kullanabilir;
diğerleri açıklamalı ret alır. Kimlikler ve SHA zinciri kesintisiz kalır.
Görev durumu/kapsamı kilit alınmadan hemen önce değişirse güncel hali esas alınır.

`Book.approval_digest` (`learning.py:616`) gösterilen kuralın tamamını,
etkilenecek karşıt kuralları ve güncel bağımlılık/dosya varlığı temelini özetler.
CLI onay beklerken yazma kilidi tutmaz. Kimlik yazıldıktan sonra transaction
içinde aynı bağlam yeniden karşılaştırılır (`cli_learn.py:300`); metin, dosya
kapsamı, roller, kanıt, devre dışı bırakma veya temel değişmişse hiçbir approve
olayı yazılmaz. Kullanıcı yeni bağlamı `learn approve` ile yeniden inceleyebilir.
İlgisiz bir kural eklenmesi onayı geçersiz kılmaz. Karşıt kuralın değişmesi
eski onayla arşivlenmesine izin vermez. Doğrudan Book API'sinin etkileşimli
bir önceki görünümü olmayan çağrıları eski imzayla çalışmaya devam eder.

## Kabul kriterleri ve doğrulama

1. 1/16/64 MiB test çıktısında izlenen Python tepe tahsisi 8 MiB altında kalır.
2. İki boru birlikte boşaltılır; kota veya okuyucu hatası başarılı kanıt üretmez.
   Mevcut süreç ağacı zaman aşımı ve gizlilik regresyonları da geçer.
3. Parça/satır/akış sınırları hassas veriyi açığa çıkarmaz; geçerli UTF-8 ve
   normal test kimlikleri korunur. Sınır aşımı kayıtta görünürdür.
4. 20 paralel ajan notu isteği üç not kotasını aşmaz; eski aktif görev/kapsam
   kontrolüyle not yazılamaz.
5. Onay ekranından sonra değişen karar bağlamı etkinleşmez; değişmeyen bağlam
   ve ilgisiz paralel kural eklenmesi normal onayı engellemez.
6. Önceki deterministik testler ve yeni regresyonlar, canlı testler kapalıyken
   geçer; kalite kapıları, istem bütçeleri ve skip koşulları gevşetilmez.

Altı kriter bu yerel, çevrimdışı kapsamda sağlandı. Yeni
`tests/test_output_learning_races.py` dosyasında **39 parametrik vaka** var.
İlk 15 vakanın 13'ü düzeltmeden önce başarısızdı. Son odaklı koşuda 39/39,
ilgili geniş grupta 283 test geçti. Bu tur mevcut test dosyaları değiştirilmedi.

Son tam paket: **952 başarılı, 27 atlanan canlı test, sıfır hata/başarısızlık**,
129,31 saniye. Önceki 913 deterministik vaka ve 39 yeni vaka başarılıdır.
XML'deki 979 vakanın atlanan 27'sinin tamamı `tests.live` altındadır.

```bash
AGENTNEXUS_LIVE=0 PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest -q -p no:cacheprovider
```

Kaynak/test/şablon hash'leri tam koşu boyunca sabit kaldı. 64 Python dosyası
3.10 sözdizimi kontrolünden geçti; bu, 3.10 yorumlayıcısında çalıştırma iddiası
değildir. Fiili ortam macOS ARM64 / Python 3.13.9'dur. Bu revizyonda yeni
Windows/Linux veya canlı Claude doğrulaması yapılmadı.

Yerel ve Git tarafından yok sayılan kanıt dizini:
`validation-evidence/output-learning-races-2026-12-01/`. Esas dosyalar
`pytest-final.log`, `pytest-final.xml`, `regressions-red.log`,
`regressions-final.log`, `output-memory.json`, `tested-source-sha256.json`
ve `verification.json`'dır. Başlangıç/son hash'ler kullanıcı dosyaları ve
önceki raporların korunduğunu kaydeder.

## Korunan sınırlar

Dokuz ajan, Fable orkestratörü, mevcut görev/kalite kapıları ve öğrenmenin
tavsiye niteliği korunmuştur. Yeni zorunlu bağımlılık veya model çağrısı yoktur.
Özet, aynı kullanıcının dosyaları değiştirebilmesine karşı kriptografik kimlik
doğrulama değildir; kilitler framework yazıcıları arasındaki tutarlılığı sağlar.
Gizli veri elemesi kalıp tabanlıdır ve bütün olası gizli verileri tanıma garantisi
vermez. Süreç yönetimi bir işletim sistemi sandbox'ı değildir.

`uv.lock`, `AGENTS.md`, önceki düzeltmeler ve raporlar korunmuştur. Global
Claude/Codex ayarları, kullanıcı izinleri, Git geçmişi ve depo görünürlüğü
değiştirilmedi. Kullanıcı deposunda commit, push, merge, release veya yayın
yapılmadı; canlı veya ücretli işlem başlatılmadı.
