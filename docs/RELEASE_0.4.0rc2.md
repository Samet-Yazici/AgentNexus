# v0.4.0-rc.2 yayın kapsamı

Tarih: 1 Aralık 2026. GitHub ön sürümüdür; PyPI yayını yapılmaz.

Bu sürüm, özel hafıza/checkpoint becerileriyle çakışmayı giderir. Ana oturum
proje notlarını ve aynı transcript dizinine bağlı Claude hafızasını kullanabilir.
Nexus alt ajanları görev kapsamını korur; yönetilen durum, ayarlar ve diğer
projeler yazma izni kazanmaz.

`agentnexus extensions list` kullanıcı/proje becerilerini ve kurulu, açıkça
etkin plugin metadata'sını sınırlı bir katalogda gösterir. Yazan uzmanlar uygun
inline becerileri aktif görev ve ajan kimliği kontrolünden sonra çağırabilir.
Fable ve salt okunur inceleyicilerin araç sınırları korunur. Katalog plugin
kurmaz, etkinleştirmez, gövdeleri topluca yüklemez ve model çağırmaz.

Fable, dokuz ajan, on bir skill, güvenlik kapıları ve sıfır zorunlu çalışma
zamanı bağımlılığı korunur. Önceki denetim düzeltmeleri bu sürüme dahildir.

## Ölçülebilir kabul kriterleri

1. Tam çevrimdışı test paketi geçmeli; 27 canlı test çalıştırılmadan atlanmalı.
   Mevcut testler, kapsam, kanıt ve inceleme kapıları gevşetilmemeli.
2. Wheel Python 3.10+, dokuz ajan, on bir skill ve sıfır zorunlu bağımlılık
   içermeli. Kaynak dosyaları test edilen revizyonla eşleşmeli.
3. Windows pilot paketinin 31 adımı temiz geçici ortamda geçmeli. Özel
   checkpoint dosyası ve sahte kullanıcı ayarları değişmemeli; ana oturumun
   izinli hafızası ile başka proje/yönetilen durum/alt ajan kapsamı ayrılmalı.
4. GitHub platform koşusunun 23 işi başarıyla tamamlanmalı. Windows x86-64/ARM64,
   Linux ve macOS sonuçları gerçek koşu bağlantısıyla ve kaynak kimliğiyle
   raporlanmalı; çalışan kontrol sonucu önceden başarılı sayılmamalı.
5. Yayın dosyaları SHA-256 özetleriyle sunulmalı; herkese açık indirmelerin
   içeriği ve etiketin kaynak revizyonu yayımdan sonra tekrar doğrulanmalı.

## Güncelleme

Yeni wheel'i mevcut sanal ortama kurduktan sonra `agentnexus --version` ile
`0.4.0rc2` sonucunu doğrulayın. Ardından `agentnexus install --scope user`
ve `agentnexus doctor --no-detect` çalıştırın. Yönetilen dosyalardaki kullanıcı
değişiklikleri çakışırsa dosyaları silmeyin. Etkin Claude oturumunu yeniden
başlatın; mevcut oturum eski hook tanımlarını taşıyabilir.

Windows kullanıcıları sürümün `AgentNexus-Windows-Pilot-0.4.0rc2.zip` dosyasını
tamamen çıkartmalı, önce `WINDOWS-KONTROL.cmd`, sonra `ONCE-OKU.txt` adımlarını
izlemelidir. Kontrol internetten paket indirmez veya gerçek ayarlara kurulum yapmaz.

## Kanıtın sınırları

- Yerel kaynak testi: macOS ARM64 / Python 3.13.9 üzerinde 1070 başarılı,
  27 atlanan canlı test. Ham yerel kayıtlar depoya veya yayın paketine konmaz.
- Gerçek Claude ajanları, Superpowers veya bir 3D servisinin uçtan uca
  çalışması canlı sınanmaz. MCP metadata'sı bağlantı doğrulaması değildir.
- Başka bir dış hafıza dizini otomatik güvenilir sayılmaz. Karmaşık veya
  desteklenmeyen beceri tanımları otomatik ajan çağrısına açılmaz.
- Yayındaki ZIP yerel olarak üretilir; CI aynı kaynak revizyonundan paket
  üretip çalıştırır. CI paketinin baytlarıyla yayın ZIP'i aynı iddia edilmez.

Ayrıntılar: [beceri uyumluluğu](EXTENSIONS.md),
[düzeltme kanıtı](FIXES_SKILL_PLUGIN_COMPAT_2026-12-01.md) ve
[platform kanıtı](PLATFORMS.md).
