# v0.4.0-rc.1 yayın kapsamı

Tarih: 1 Aralık 2026. Bu sürüm, proje bazlı öğrenme motorunu ve devir teslim
denetiminin ardından onaylanan beş düzeltme grubunu birlikte sürümler.
GitHub ön sürümüdür; depo herkese açıktır. PyPI yayını yapılmaz.

## Değişiklikler

- Gizli öğrenme metninin ve test kimliklerinin saklanması önlendi. Test kanıtı
  göreve, komuta, tura ve gerçekten test edilen içeriğe bağlandı.
- Unicode kapsam çakışmaları ve öğrenme durumunun yedekleme/taşıma akışı
  düzeltildi.
- Bağımsız inceleme kararına transcript doğrulaması eklendi. İç içe bağımsız
  projeler arasında komut, yazma ve transcript sınırları güçlendirildi.
- Test çıktısı sınırlı bellekle işleniyor. Öğrenme kotası ve onayı ortak
  kilit altında yeniden kontrol ediliyor.
- Kurulum dosyaları kullanıcı verisinin üzerine yazılmadan yayımlanıyor;
  değiştirilen dosyalar kurtarma için korunuyor. Öğrenme formatı 2 fark
  kayıtları, arşivler ve checkpoint kullanıyor.

Fable, dokuz ajan, on bir skill, proje hafızası ve görev mimarisi korunur.
Yeni model sağlayıcısı veya çalışma zamanı bağımlılığı eklenmez.

## Yayına hazırlıkta bulunan platform farkları

İlk GitHub CI koşusunda 23 işin 16'sı geçti. Altı Windows işi, büyük test
verisinin 32.767 karakterlik ortam değişkeni sınırını aşması nedeniyle aynı
regresyonda başarısız oldu. Veri aynı boyut ve içerikle çocuk süreçteki bir
betikte üretilerek taşınabilir hale getirildi; gizlilik assertion'ları korundu.

Intel macOS işinde 16 MiB kısa satır çıktısı, bellek izleme açıkken 30 saniyelik
ölçütü aştı. Aynı bitişik satırlar, gizli değer bağlamı sabitlenince toplu
işleniyor. Süre ve bellek sınırları yükseltilmedi. Yedi yeni vaka ve önceki
uygulamayla 300 deterministik rastgele karşılaştırma eşdeğerliği doğruladı.
Yerel macOS ARM64 / Python 3.13.9 ölçümünde 16.773.120 karakter tekrarlı çıktı
12,298 saniyeden 0,992 saniyeye indi; izlenen tepe Python tahsisi 116.550 bayttı.
Bu sentetik tekrar ölçümüdür; bütün test çıktıları için hızlanma iddiası değildir.

## Ölçülebilir kabul kriterleri

1. Tam çevrimdışı test paketi geçmeli; canlı testler atlanmalı ve mevcut
   kalite kapıları gevşetilmemeli.
2. Wheel yalnız ürün dosyaları ve paket metadata'sı içermeli. Dokuz ajan,
   on bir skill, Python 3.10+ ve sıfır zorunlu bağımlılık doğrulanmalı.
3. Wheel temiz bir geçici ortama çevrimdışı kurulabilmeli. Pilot kontrolünün
   22 adımı; kurulum, güncelleme, kurtarma, görev, test, bütünleştirme,
   öğrenme arşivi/geri alma ve kaldırmayı doğrulamalı.
4. Platform kanıtı gerçek çalıştırmanın platformu ve revizyonuyla raporlanmalı.
   Bir macOS sonucu Windows veya Linux sonucu olarak gösterilmemeli.
5. Yayın dosyalarının SHA-256 özetleri bulunmalı; uzak etiketin kaynak
   revizyonu ve yayın dosyaları doğrulanmalı.

## Paketleri yeniden üretme

```bash
uv build --out-dir dist/release
python scripts/build_windows_pilot.py --wheel-dir dist/release --output-dir dist/release/pilot
```

`uv` yalnız geliştirme/paketleme aracıdır. Kurulu ürünün bağımlılığı değildir.
Windows ZIP dosyası `WINDOWS-KONTROL.cmd`, Python kontrolü, Türkçe kurulum
metni, wheel ve dosya özetlerini içerir. Kontrol gerçek Claude ayarlarına
kurulum yapmaz; geçici kullanıcı ve proje kullanır. Model çağırmaz.

## Uyumluluk ve kalan sınırlar

- Öğrenme formatı 1 okunur; format 2 deposuna eski yazıcılar bağlanmamalıdır.
  Yedekler aktif günlüğü ve bütün öğrenme arşivlerini birlikte içermelidir.
- Eski doğrulanmamış incelemeler yeni paket/yanıt veya etkileşimli kullanıcı
  onayı ister. Eski kanıtlar otomatik doğrulanmış sayılmaz.
- Hard link desteği olmayan dosya sistemleri güvenli hata verir. Ağ dosya
  sistemleri desteklenmez. Kurtarma dosyaları ve öğrenme geçmişi otomatik
  silinmez; toplam disk kullanımı sınırsız geçmişle büyüyebilir.
- Windows/Linux üzerinde gerçek Claude ajanlarının yeni protokolü, Fable
  erişimi ve otonom geliştirme güvenilirliği bu yayında canlı test edilmez.
- Görev paketi token maliyeti için toplam bütçe optimizasyonu ve Git farkı
  üretiminin büyük çıktılardaki bellek kullanımı kalan işlerdir.

Test ve platform sonuçları [platform belgesinde](PLATFORMS.md), düzeltme
kanıtları tarihli `FIXES_*.md` raporlarında tutulur. Tarihli raporlardaki
"yerel/commit edilmemiş" ifadeleri raporun yazıldığı anı anlatır.
