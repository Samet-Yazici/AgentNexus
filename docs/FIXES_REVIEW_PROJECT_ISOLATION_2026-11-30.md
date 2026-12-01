# Bağımsız inceleme kimliği ve proje izolasyonu

30 Kasım 2026. Taban `71a0ef8de8554ed642371eaa710881f3d97bae6a`, dal
`feature/learning-engine`. Önceki gizlilik, test kanıtı, Unicode kapsamı ve
öğrenme hafızası düzeltmelerinin üzerine uygulanmıştır. Değişiklikler yereldir.

## O01: Bağımsız kararın doğrulanması

Önceden uygulayıcının yazdığı kanıtlanmış review reddediliyor, kimliği
bulunamayan reported review ise geçebiliyordu. Orkestratörün verdiği
`task review --reviewer reviewer` komutu gerçek reviewer kararına bağlı değildi.

`approvals.py:261` artık belirtilen `nexus-reviewer` veya `nexus-security`
ajanının kendi son asistan yanıtını doğrular. Salt okunur ajanlara Bash, Write
veya Edit verilmedi; orkestratör kararı aktarmaya devam eder.

`cli_runtime.py:509` tarafından üretilen inceleme paketi, her karar için
`AGENTNEXUS_REVIEW` ve JSON içeren bir yanıt satırı taşır. İnceleyici ilk
satırda kendi `VERDICT` kararını, sonunda yalnız o karara karşılık gelen
işaret satırını döndürür. Doğrulayıcı şunları birlikte ister:

- Gerçek rolü belirleyen subagent metadata, aynı oturum kimliği ve projeye ait cwd.
- Model alanı bulunan nihai asistan yanıtı; ara tool call veya aktarma komutu yetmez.
- Proje kimliği, görev, tur, içerik fingerprint'i ve kararın birebir eşleşmesi.
- Kayıttan önceki 15 dakikalık pencere; saat yuvarlaması için 5 saniyelik tolerans.
- Tek ve tutarlı VERDICT/işaret; tek raporun tek kayıt için tüketilmesi.

`review_agent_type`, `review_report_id`, `verified_review`, `review_session`
ve `verification_source: claude-code-review-transcript` karar kanıtını gösterir.
Aktaranın `issuer_agent_type` alanı ayrı kalır. `task verify-approval` JSON
çıktısı bağımsız `reviews` ve orkestratör `approvals` kayıtlarını ayrı gösterir.
`verified_now`, o çağrıda yeni karar/komut kanıtı bulunan kayıt sayısıdır;
tek başına bağımsız incelemenin geçtiği anlamına gelmez. Kapı sonucu ve karar
kanıtı alanları esas alınmalıdır.

`gates.py:220` ve review kapısı eksik kimlik kanıtını başarısız sayar.
Doğrulanmamış approve daha önceki bir itirazı kapatamaz. Kullanıcının kendi
terminalinden verdiği mevcut onay akışı korunur. `task gates` bellekte
doğrular; `task verify-approval`, finish ve complete kilitli görev işlemiyle
kaydeder. Eski issuer kaydı bulunan fakat bağımsız kararı doğrulanmamış
kayıtlar da yeniden denetlenir (`cli_tasks.py:699`).

Uyumluluk: Eski review kaydı silinmez veya sessizce doğrulanmış yapılmaz.
Gerekli inceleme için yeni paket ve ilgili ajanın yeni yanıtı, ya da kullanıcının
terminal onayı gerekir. Metadata/yanıt biçimi doğrulanamıyorsa kapı kapalı kalır.

## O02: İç içe projelerin ayrılması

`detect.py:57` içindeki ortak sahiplik kontrolü, dizin öneki yerine en yakın
başlatılmış AgentNexus kökünü kullanır. Gerçek görev worktree'leri mevcut
canonical kök davranışıyla ana projeye aittir; sıradan alt dizinler geçerlidir.

- `guards.py:367`, `:388`, `:485`: cwd, ardışık cd ve açık project-dir hedefleri
  denetlenir. Bağımsız iç proje, dış projenin komutu olarak çalıştırılamaz.
- `guards.py:545`: tüm projeyi kapsayan bir görev bile iç bağımsız projeye
  Write/Edit izni veremez.
- Ajan çağrıları `--session` veya `CLAUDE_CODE_SESSION_ID` ile kimlik seçemez.
  Kullanıcının doğrudan terminaldeki CLI seçenekleri kaldırılmamıştır.
- `approvals.py:52`: bağımsız karar ve orkestratör onayı aynı proje sınırını
  uygular. Komuttaki project-dir/session ve önceki cd bölümleri de kontrol edilir.
- `metrics.py:176`: iç projenin transcript'i dış projenin metriği sayılmaz.
- Kalıcı review kanıtının project_id alanı kapıya verilen kökle karşılaştırılır;
  başka projeden kopyalanmış doğrulama alanları review kapısını geçemez.

Mevcut durum adreslemesi ve proje kimliği algoritması değiştirilmedi.
İç içe iki projenin aynı T-0001/L-0001 adlarını kullansa da görev ve öğrenme
günlüklerinin ayrı kaldığı regresyonla sınanır.

## Ölçülebilir kabul kriterleri

1. Kimliksiz veya yalnız aktarılmış review, gerekli inceleme kapısını geçemez.
2. Gerçek salt okunur reviewer/security final yanıtı doğru bağlamda geçebilir;
   yanlış rol, proje, görev, tur, fingerprint, oturum veya zaman geçemez.
3. Tek karar iki review kaydına kullanılamaz; doğrulanmamış onay itirazı kapatamaz.
4. Bağımsız iç projeye CLI, Write/Edit, onay veya metrik aktarımı izni verilmez;
   normal alt dizinler ve görev worktree'leri çalışır.
5. Mevcut tamamlanma, kritik onay, sahiplik, guard, öğrenme ve önceki güvenlik
   regresyonları geçer; test/istem bütçesi veya skip koşulu gevşetilmez.
6. Testler canlı çağrı olmadan çalışır; mevcut kullanıcı dosyaları korunur;
   yeni zorunlu bağımlılık veya model çağrısı eklenmez.

## Doğrulama ve sınırlar

`tests/test_review_isolation.py` içinde 46 yeni parametrik vaka vardır.
İlk 29 vakadan 28'i düzeltme öncesi başarısızdı. Sonraki 17 vaka pozitif
worktree/alt dizin akışını, CLI üzerinden kalıcı kanıtı, tekrar kullanımı,
bozuk kimliği, geçmiş itirazı ve ayrı günlükleri kapsar.

Eski testlerin geçerli review fixture'ları artık gerçek doğrulayıcının okuduğu
sentetik, salt okunur ajan transcript'leri üretir. Başarı/başarısızlık
assertion'ları, güvenlik kapıları ve canlı skip koşulları gevşetilmedi.
İlk geniş koşu bu eski fixture varsayımlarını gösterdi; güncellenen odaklı
grupta 356 test geçti. Ardından tam koşu tek istem bütçesi hatası buldu:
ek açıklama 8.453 karaktere çıkmıştı. Orkestratör açıklaması kısaltıldı;
mevcut 8.200 sınırı korunarak 8.186 karakter ve ilgili test başarıyla doğrulandı.

Son tam koşu: **913 başarılı, 27 atlanan canlı test, sıfır hata/başarısızlık**,
134,69 saniye. Önceki 867 deterministik test ve 46 yeni vaka başarılıdır.
Yukarıdaki altı kabul kriteri bu çevrimdışı kapsamda sağlanmıştır.

```bash
AGENTNEXUS_LIVE=0 PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest -q -p no:cacheprovider
```

JUnit XML toplamı 940 vakadır; atlanan 27 vakanın tamamı `tests.live`
altındadır. Test edilen kaynak/test/şablon hash'leri koşu boyunca aynı kaldı.
`git diff --check` ve 63 Python dosyasında 3.10 sözdizimi kontrolü geçti.
Bu kontrol Python 3.10 yorumlayıcısında çalıştırma iddiası değildir.

Çalıştırma ortamı macOS ARM64 / Python 3.13.9'dur. Tam günlük, XML, ilk kırmızı
regresyonlar, ara koşular, başlangıç ve son hash'ler yerel, Git tarafından
yok sayılan `validation-evidence/review-project-isolation-2026-11-30/`
dizinindedir. Esas dosyalar `pytest-final.log`, `pytest-final.xml`,
`tested-source-sha256.json` ve `verification.json`'dır. `uv.lock`, `AGENTS.md`
ve önceki raporların hash'leri başlangıçla aynıdır.

Bu değişiklik için canlı Claude çağrısı veya yeni Windows/Linux koşusu
yapılmadı. Transcript biçimi belgelenmiş kararlı bir Claude Code sözleşmesi
değildir; bu sürümün yeni yanıt protokolü çevrimdışı fixture'larla doğrulanır.
Aynı işletim sistemi kullanıcısı transcript, metadata ve durum dosyalarını
taklit edebilir. Bu kontroller kriptografik kimlik, incelemenin anlamsal
kalitesi veya dosya sistemi sandbox'ı garantisi değildir.

Dokuz ajan, Fable orkestratörü, araç kısıtları ve öğrenme motorunun tavsiye
niteliği korunmuştur. Global Claude/Codex ayarları ve kullanıcı izinleri
değiştirilmedi. Kullanıcı deposunda commit, push, merge, release veya yayın
yapılmadı; canlı test başlatılmadı.
