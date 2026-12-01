# Kurulum yarışları ve öğrenme günlüğünün büyümesi

1 Aralık 2026. Dal `feature/learning-engine`, taban
`71a0ef8de8554ed642371eaa710881f3d97bae6a`. Değişiklikler yereldir ve commit
edilmemiştir. Önceki dört düzeltme grubunun kaynakları, testleri ve raporları
korunmuştur.

## O06: Kurulumda kontrol ile dosya işlemi arasındaki yarış

`installer.py:242` aynı hedefteki kurulum/kaldırmayı ortak kilitle seri yapar.
Hedef anahtarı Unicode ve harf eşdeğerliğinde muhafazakârdır; ayrı Linux
hedeflerini de sıraya alabilir, fakat dosya erişim izni vermez. Planın manifesto
özeti uygulama başında yeniden kontrol edilir. Eski plana sessizce devam edilmez.

`_write_guarded` (`installer.py:295`) dosyayı önce tamamen hazırlar, niyeti
kaydeder ve yalnız boş hedef adına hard link ile yayımlar. Araya giren kullanıcı
dosyası `replace` ile ezilemez. Manifesto yazımı da aynı protokolü kullanır.

Güncelleme/kaldırmada eski dosya inode'u atomik olarak kurtarma konumuna ayrılır
(`installer.py:261`). Özet tekrar karşılaştırılır; değişmiş dosya, yeni bir
kullanıcı dosyasını ezmeden geri bağlanır. Eski inode silinmez. Editör hâlâ onu
açık tutuyorsa geç yazdığı veri kurtarma dosyasında bulunur. Yeni sürümün mode
bitleri önceki dosyadan alınır; kullanıcı izinleri değiştirilmez.

Kurtarma dosyaları normalde kullanıcı durum dizinindeki
`install-recovery/<hedef-anahtarı>/<işlem>/<göreli-yol>` altında tutulur. Yeni
kurtarma dizini POSIX'te 0700 moduyla oluşturulur. Başka diske rename mümkün
değilse, inode kaynak dizindeki gizli `.agentnexus-recovery-*` dosyasında kalır.
Bu yol işlem sonucunda raporlanır; kopyalar otomatik silinmez. Böyle bir dosya
boş dizin temizliğini engelleyebilir; kullanıcı verisi uğruna korunur.

### Kesinti makbuzu

Yeni oluşturmalarda pending kaydı dev/ino ve staging bağlantısını taşır
(`installer.py:213`). Dosya yayımlanıp manifesto tamamlanmadan süreç kesilirse
bu bağlantı inode'u canlı tutar; numarası başka dosyaya yeniden verilemez.
Sonraki kurulum ancak hem içerik hem bu nesne kimliği eşleşirse dosyayı benimser.
Araya giren özdeş bir kullanıcı dosyası aynı içerik diye sahiplenilmez.
Başarısız yayımın makbuzu da özdeş kullanıcı dosyasının kaldırılmasına yol açmaz.
Eski v0.3.0 pending niyet kayıtları önceki kurtarma davranışını korur; yeni
nesne kanıtına geriye dönük dönüştürülmez.

Sınırlar: Bu, bütün dosya sistemlerinde taşınabilir bir compare-and-swap veya
sandbox değildir. Kilit kullanmayan bir süreç üst dizinleri değiştirebilir.
Eski dosyanın ayrılması ile yeni adın yayımı arasında kısa bir boşluk olabilir;
20 dosyanın birlikte tek atomik paket olarak değiştiği iddia edilmez. Hard link
yayımını desteklemeyen dosya sisteminde işlem güvenli hata verir. Windows açık
dosyanın yeniden adlandırılmasına izin vermiyorsa izinler değiştirilmeden
durulur. Native Windows/Linux çalıştırması bu turda yapılmadı.

## O07: Günlük, çalışma görünümü ve tarihçe

Öğrenme motoru mevcut olay günlüğü ve SHA zinciri mimarisinde kaldı.
`Book` (`learning.py:459`) yeni kuralı tam, sonraki değişiklikleri alan farkları
ve liste ekleri olarak yazar. Büyüyen kanıt listesi her olayda baştan saklanmaz.
`journal_format: 2` bu kayıtları tanımlar; format 1 geçmişi okunmaya devam eder.
Tanınmayan gelecek formatları açıklamalı hata verir.

`LearningStore.load()` (`learning.py:892`) kayıtları akıtarak güncel olguları
oluşturur. Eski bütün kayıt listesi ve her sürümün deepcopy kopyası tutulmaz.
Kalıcı, güncelliği dosyadan bağımsız bir cache eklenmedi. `snapshots[id]`
uyumluluk arayüzü açıkça istendiğinde o kuralın geçmişini tembel yükler.
`learn inspect` yalnız o kuralın geçmiş metadata'sını akıtır; rollback önceki
farklı durumu ararken bütün tam sürümleri biriktirmez. Bekleyen işlem olayları
ve okunmuş görünümün sıra sınırı korunur.

### Checkpoint ve arşiv

Yazma transaction'ı 256 olay veya 8 MiB yeni veri eşiğinde checkpoint üretir;
büyük bir görünümü her küçük yazıda kopyalamamak için en az önceki checkpoint
kadar yeni bayt birikmesini bekler. Uzun eski günlük ilk uygun transaction'da
bir kez arşivlenir. Salt okunur yükleme kendi başına depoyu değiştirmez.

Checkpoint güncel kuralları, gözlemleri, aktarımları, retleri ve karar sayısını
tutar. Önce eski dosya `learning-<sıra>.jsonl` adına bağlanır; yeni checkpoint
fsync edildikten sonra etkin dosya atomik yayımlanır (`learning.py:895`). Etkin
dosyanın kaybolduğu bir ara durum yoktur. Arşivleme veya yayım hatasında zaten
kalıcılaşmış olaylar korunur; sahipsiz kalan kurtarma arşivi silinmez ve doctor
notunda gösterilir.

Normal paket yolu etkin zinciri ve en yakın arşiv ankrajını kontrol eder;
eski sürümleri yeniden oynatmaz. `learn doctor` bütün referanslı arşiv zincirini
akıtır ve her checkpoint görünümünü tarihçeden çıkan durumla karşılaştırır.
Eksik/bozuk ankraj, proje/yol uyuşmazlığı ve bozuk arşiv raporlanır. SHA zinciri
aynı kullanıcı yetkili sürece karşı kriptografik imza değildir.

`state.iter_journal` (`state.py:219`) doğrulama sırasında liste biriktirmez.
Kuyruk sorgusu (`state.py:257`) büyük son satırda bütün dosyaya atlamak yerine
okuma penceresini kademeli büyütür. Bozuk kuyruk onarımı (`state.py:331`) de
parçalı kopyalar. Yedekleme/taşıma checkpoint, delta, arşiv ve bozuk kuyrukları
korur; eski LearningStore nesnesi taşınan konumu izlemeye devam eder.

Geçmiş otomatik silinmez. Toplam disk kullanımı yeni olgu ve denetim geçmişiyle
büyür; sabit disk kotası iddiası yoktur. Çalışma belleği güncel olgular ve etkin
segmentle ölçeklenir; açıkça tam geçmiş isteyen API çağrıları daha fazla bellek
kullanabilir. Format 2 deposuna yazan bütün AgentNexus süreçleri bu güncel
çalışma zamanını kullanmalıdır. Eski yazıcılarla aynı depoyu paylaşmak
desteklenmez; eski sürüm delta/checkpoint kayıtlarını anlayamaz.

## Ölçümler

Aynı 3.000 sürümlük, tek kurallı fixture için:

| İşlem | İzlenen Python tepe tahsisi |
|---|---:|
| Önceki normal yükleme | 22.970.774 bayt |
| Yeni format 1 akışlı yükleme | 32.911 bayt |
| Checkpoint sonrası yükleme/seçim | 164.263 bayt |

Yeni akışlı yükleme/seçim 0,486 saniye, checkpoint sonrası aynı güncel görünüm
0,0034 saniye sürdü. Etkin günlük 2.940.719 bayttan 1.216 bayta indi; eski
baytların tamamı arşivde kaldı ve 3.000 sürümün tamamı yeniden okunabildi.
Bu tek fixture ölçümüdür; tüm uygulama için hız katsayısı veya RSS ölçümü değildir.

| Bir kurala eklenen güncelleme | Önceki günlük | Delta günlüğü |
|---|---:|---:|
| 100 | 579.608 bayt | 64.721 bayt |
| 200 | 2.098.508 bayt | 128.721 bayt |

Kabul eşiği: normal yükleme, doctor ve bozuk kuyruk onarımında 3.000 sürüm için
4 MiB Python tepe tahsisi altında kalmak; 100 -> 200 güncellemede günlük boyutunu
2,5 katın altında artırmak. Bu eşikler geçti. Çok büyük son satır testinde de
tahsis arşiv boyutuyla değil son kayıt boyutuyla sınırlı kaldı.

## Kabul kriterleri ve test kanıtı

1. Checkpoint/yayım/silme aralıklarında gelen kullanıcı verisi hedefte veya
   raporlanan kurtarma inode'unda korunur; yeni kullanıcı adı üzerine yazılmaz.
2. Aynı hedefte gerçek paralel kurulumlar çakışmaz; eski plan reddedilir ve
   manifesto içindeki özetler dosyalarla tutarlı kalır. Mode bitleri korunur.
3. Kesilmiş oluşturmada nesne makbuzu canlı kalır; özdeş kullanıcı dosyası
   benimsenip sonraki uninstall tarafından silinmez.
4. Normal öğrenme okuması/paket üretimi tarihçeyi biriktirmez; fark kayıtları
   gereksiz tam kopyaları kaldırır, checkpoint maliyeti amorti edilir.
5. Altı gerçek paralel yazıcı ve rotasyon bütün olguları birer kez korur;
   arşiv hatası, yayım hatası, bozulma, geri alma, yedekleme ve taşıma sınanır.
6. Önceki kalite kapıları ve test beklentileri korunur; canlı testler kapalı
   tam paket ve yeni regresyonlar geçer.

Altı kriter bu yerel çevrimdışı kapsamda sağlandı. Yeni
`tests/test_install_learning_growth.py` dosyasında **38 parametrik vaka** var.
İlk 9 vakanın tamamı düzeltme öncesinde başarısızdı. Son odaklı koşu 38/38
başarılıdır. Mevcut test assertion'ları ve skip koşulları değiştirilmedi.
`conftest.py` yalnız miras alınan `AGENTNEXUS_USER_DIR` değerini sahte HOME
fixture'ında temizleyerek test kurtarma/kilit verisinin gerçek kullanıcı
dizinine gitmesini engelleyecek şekilde güçlendirildi.

Nihai tam koşu: **990 başarılı, 27 atlanan canlı test, sıfır hata/başarısızlık**,
164,77 saniye. Önceki 952 deterministik vaka ve 38 yeni vaka başarılıdır.
1017 XML vakanın atlanan 27'sinin tamamı `tests.live` altındadır.

```bash
AGENTNEXUS_LIVE=0 PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest -q -p no:cacheprovider
```

Nihai koşuda kaynak/test/şablon hash'leri sabit kaldı. Ara tam koşu sırasında
kesinti makbuzu ek olarak güçlendirildiğinden o koşu kabul kanıtı sayılmadı;
son koşu sabit kaynakla yeniden alındı. `git diff --check` ve 65 Python
dosyasında 3.10 sözdizimi kontrolü geçti. Gerçek ortam macOS ARM64 /
Python 3.13.9'dur; 3.10 yorumlayıcısı veya yeni Windows/Linux koşusu iddiası yoktur.

Kanıtlar yerel ve Git tarafından yok sayılan
`validation-evidence/install-learning-growth-2026-12-01/` dizinindedir:
`pytest-final.log`, `pytest-final.xml`, `regressions-red.log`,
`regressions-final.log`, `learning-memory-growth.json`,
`tested-source-sha256.json` ve `verification.json` esas dosyalardır.

Dokuz ajan, Fable orkestratörü, mevcut hafıza/görev/güvenlik kapıları ve
öğrenmenin tavsiye niteliği korunmuştur. Zorunlu yeni bağımlılık, sağlayıcı veya
model çağrısı eklenmedi. Kullanıcı değişiklikleri, `uv.lock`, `AGENTS.md` ve
önceki raporlar korundu. Global Claude/Codex ayarları, kullanıcı izinleri, depo
görünürlüğü ve Git geçmişi değiştirilmedi. Kullanıcı deposunda commit, push,
merge, release veya yayın yapılmadı; canlı veya ücretli işlem başlatılmadı.
