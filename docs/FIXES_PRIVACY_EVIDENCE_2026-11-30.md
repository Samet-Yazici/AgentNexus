# Gizlilik ve test kanıtı düzeltmeleri

30 Kasım 2026. Taban: `71a0ef8`, `feature/learning-engine`.
Samet'in devir raporu sonrasındaki onayı yalnız bu düzeltme grubunu kapsar.

## Düzeltilen davranışlar

| Devir bulgusu | Düzeltme |
|---|---|
| Y04, uzun öğrenme metninde gizli veri | Ham veya normalleştirilmiş metin 400 karakteri aşarsa metin ve özeti saklanmadan ret olayı yazılır. Ret/devre dışı bırakma gerekçeleri de kayıttan önce elenir. |
| Y05, başarısız test kimliğinde gizli veri | Test kimlikleri maskelenir; çok satırlı anahtarlar kuyruk kesilmeden önce temizlenir. Journal, snapshot, test hafızası ve görev paketine aktarım regresyonla sınanır. |
| Y01, shared testin eski içeriği yeni içeriğe bağlaması | Koşudan önceki ve sonraki kapsam özeti karşılaştırılır. Değişim varsa geçen çıkış kodu korunur fakat kanıt içerik kapısını geçemez ve tekrar kullanılamaz. Shared tamamlamada içerik görev transaction'ında yeniden kontrol edilir. |
| Y02, eksik fingerprint ve bağlar | Gerekli kanıtta kayıtlı veya güncel fingerprint eksikse kapı başarısızdır. Kapsamdaki sembolik bağ, bağ içeren üst bileşen veya Windows reparse point için özet üretilmez. Dosya/bayt limitleri ve I/O hatası da sessiz geçiş sağlamaz. |
| Y07, eski koşunun yeni tura kaydı | Tur, oturum, writer claim, dosya kapsamı, rol veya workspace değişmişse sonuç güncel göreve kaydedilmez. Nabız güncellemeleri normal şekilde devam edebilir. |
| O04, yanlış red-green puanı | Öğrenme, reproduction kapısıyla ortak komut/zaman seçicisini kullanır. Farklı komut, reported fail, geç gelen fail, eski turdaki green veya içerik değişiminde geçersizleşmiş green puan üretmez. |

Ek kanıt kontrolleri: kayıp görev worktree'sinin yerine ana proje dizininde
test çalıştırılmaz ve eski tree özetiyle tamamlama yapılmaz. Bütünleştirme
sonrası test çıkışı 0 olsa bile git ağacı veya çalışma içeriği değişmişse
bütünleştirme geri alınır; görev tamamlanmaz ve kullanıcı dalı ilerletilmez.

## Regresyon ve uyumluluk

50 yeni parametrik vaka eklendi: `tests/test_evidence_privacy.py` ve
`tests/test_workspace.py`. Yeni paketin ilk hali düzeltme öncesinde 35 hatayı
yeniden üretti. Sonraki ek vakalar normalleştirme sınırlarını, geçerli test
tekrar kullanımını, kayıp worktree'yi ve post-merge içerik değişimini sınar.

Eski saf Board testleri dosya okumadan sentetik kanıt üretir. Bunların
pozitif senaryolarına kayıtlı ve güncel fixture fingerprint'i eklendi;
mevcut assertion'lar ve test zorunlulukları korundu. `None` fingerprint'i
sessizce geçiren bir uyumluluk seçeneği eklenmedi.

Python 3.10 sözdizimi kontrolü başarılıdır. Çalıştırma doğrulaması macOS ARM64,
Python 3.13.9 üzerindedir; Windows ve Linux'ta bu değişiklik grubu henüz
çalıştırılmış sayılmaz. İlgili platform davranışları mevcut CI'da ayrıca
doğrulanmalıdır.

Son tam test koşusu: **847 başarılı, 27 atlanan canlı test, sıfır hata veya
başarısızlık**, 134,14 saniye. Önceki 797 deterministik vakanın tamamı ile 50
yeni vaka geçmiştir. `git diff --check` ve değişen Python dosyalarının Python
3.10 sözdizimi kontrolü de başarılıdır.

```bash
AGENTNEXUS_LIVE=0 PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest -q -p no:cacheprovider
```

XML, tam test günlüğü, ilk kırmızı regresyon günlüğü ve dosya hash'leri,
Git'in yok saydığı `validation-evidence/privacy-evidence-fixes-2026-11-30/`
dizinindedir. Tam test paketi için `pytest-final.xml` ve `pytest-final.log`
dosyaları esas alınmalıdır; ilk kırmızı koşu sonradan eklenen vakaları içermez.

## Korunan sınırlar

- Fable, dokuz ajan, on bir skill, Claude Code-only sağlayıcı ve bağımlılıksız çekirdek korundu.
- `uv.lock`, önceki devir raporu ve kök `AGENTS.md` değiştirilmedi. Kapsam dışı 88 izlenen dosyanın hash'i önceki kaynakla aynı kaldı.
- Eski journal'lar veya kullanıcı hafızası otomatik yeniden yazılmadı. Daha önce saklanmış sırlar bu değişiklikle geriye dönük silinmez.
- Maskeleme örüntü tabanlıdır. Doğrulama komutunun argümanları mevcut sözleşme gereği maskesiz saklanır; sırlar komut satırına doğrudan yazılmamalıdır.
- Başlangıç/bitiş hash'i ve görev kilidi, iş birliği yapmayan süreçlere karşı dosya sistemi sandbox'ı değildir; arada değişip eski haline dönen içerik için mutlak kanıt sağlamaz.
- Unicode kapsam çakışması, öğrenme backup/location, review kimliği, çıktı belleği, diğer yarışlar ve paket bütçesi gibi kalan devir bulguları bu grubun dışında bırakıldı.
- Canlı Claude testi yapılmadı; kullanıcı deposunda push, merge, release veya yayın yapılmadı. Git işlemleri testlerin geçici fixture depolarıyla sınırlıydı. Kaynak değişiklikleri yerelde ve commit edilmemiş durumdadır.
