# Özel hafıza/checkpoint ve kullanıcı plugin uyumluluğu

1 Aralık 2026. Taban `46d0bb49fd7494fd308883af88e07f9e507502bd`, dal
`feature/learning-engine`. Değişiklikler yereldir ve commit edilmemiştir.
Bu çalışma mevcut GitHub ön sürümünü veya kullanıcının kurulumunu değiştirmedi.

## Kapsam ve uygulama

İlk talep özel hafıza/checkpoint becerilerinin çakışmasını gidermekti. Devamında
kullanıcının kurulu Claude Code becerilerini ve plugin'lerini tanıyıp uygun
görevlerde kullanmak kapsama eklendi. Dokuz ajan, Fable, on bir Nexus becerisi,
öğrenme günlüğü ve görev mimarisi korundu. Zorunlu bağımlılık eklenmedi.

### Ana oturum ile görev ajanını ayırma

Nexus becerilerinin ön bilgisi artık `guard-write session` kullanır. Kimliği
olmayan gerçek ana oturum, normal proje dosyalarını aktif ajan görevinin kapsamı
olmadan düzenleyebilir. Ana oturum kontrolü bir Task claim oluşturmaz ve ajan
koruması gözlendi kanıtı sayılmaz. Ajan metadata'sı varsa (boş/bozuk olsa bile)
çağrı sıkı görev ajanı yoluna döner. Argümansız eski hook da sıkı kalır.

Projenin `.claude/memory/` ve `.claude/checkpoints/` veri alt ağaçları ile ana
hook girdisinin aynı oturuma ait transcript bucket'ındaki veri alanları izinli
istisnalardır. Başka bucket, alt ajan transcript'i, symlink/junction, yönetilen
Nexus dosyaları, Claude ayar/ajan/skill/plugin tanımları ve başka başlatılmış
proje bu istisnayı kullanamaz. İstisna dışındaki proje dışı sınırlar korunur.

Farklı bir Git ortak kökü bucket'ı veya özel `autoMemoryDirectory` gibi proje
dışı düzenler otomatik güvenilir sayılmaz. Böyle bir durumda hedef yol ayrıca
değerlendirilmelidir. Hook dosya sistemi sandbox'ı veya kriptografik kimlik değildir.

### Kurulu yetenekleri tanıma ve kullanma

`extensions.py` ve `extensions list` komutu, kaynakları değiştirmeden küçük
bir metadata kataloğu üretir. Proje/kullanıcı becerileri, eski düz komut
dosyaları ve kurulu/etkin sürüm 2 plugin kayıtları desteklenir. Plugin kapsamı
ve etkinlik önceliği uygulanır. MCP komutları, env değerleri ve bağlantı
bilgileri çıktı olarak verilmez; yalnız ad ve `configured-unverified` durumu
raporlanır. Skill gövdeleri kataloğa veya öğrenme hafızasına kopyalanmaz.

Tarama 256 girdi, JSON 256 KiB, başlık 16.384 karakter, açıklama 160 karakter,
çıktı varsayılan 20 / en çok 50 kayıtla sınırlıdır. FIFO, symlink/reparse,
manifest yol taşması, gizli açıklama/ad, bozuk veya desteklenmeyen metadata
örnekleri sınanır. Yeni cache, kurulum, etkinleştirme, ağ veya model çağrısı yoktur.

Beş yazan uzman Skill aracını ve `guard-skill` kontrolünü alır. Kontrol her
çağrıda güncel katalog, tam beceri kimliği, modelin çağırabilmesi, inline bağlam,
skill hook'u olmaması ve mevcut ajan/görev bağını doğrular. Yeni bağlam açan,
hook ekleyen, kullanıcıya özel, eksik veya desteklenmeyen beceriler ajan için
kapalı-başarısızdır. İzinli çağrı normal Claude izin akışını otomatik onaylamaz.

Fable ilgili küçük kataloğu sorgular ve seçilen ID'yi görev açıklamasına koyar;
yazan uzman onu gerektiğinde çağırır. Salt okunur roller ve Fable Skill/MCP
yetkisi kazanmaz. Kullanıcıya özel/fork/hook/MCP-only işler ana oturuma bırakılır;
alt ajanlar Nexus görev sınırlarını kendiliğinden devralmaz. Ücretli/dış etkili
işlem için kullanıcı yetkisi gerekir. Başka bir orkestratör başlatılmaz.

## Kabul kriterleri ve sonuç

| Kriter | Yerel sonuç |
|---|---|
| Ana oturumdaki özel hafıza/checkpoint işleri çalışmalı | Proje verileri, Claude veri klasörleri ve oturuma bağlı auto memory testleri geçti |
| Görev ajanları aynı kapsam/kimlik sınırında kalmalı | Yeni ve eski hook yollarında pozitif/negatif regresyonlar geçti |
| Nexus/Claude/git yönetilen dosyaları ve projeler arası sınır korunmalı | Yapılandırma, sibling/nested proje, symlink ve transcript negatifleri geçti |
| Keşif yalnız metadata olmalı ve yan etki üretmemeli | Gizli body/env/komut verisi çıkmadı; dosya içerikleri aynı kaldı; FIFO testi tamamlandı |
| Beceri çağrısı kapıları atlamamalı | Güncel metadata ve görev/claim kontrolü geçti; Skill tek başına ajan guard kanıtı sayılmadı |
| Mevcut test ve kapılar gevşetilmemeli | Eski test dosyalarının tamamı aynı; çekirdek dosya özetleri değişmedi |
| Fable istem bütçesi korunmalı | 8.189 -> 8.159 karakter; mevcut 8.200 sınırı aynı |
| Eski kurulum özel kullanıcı dosyalarını koruyarak güncellenmeli | Gerçek rc.1 kaynaklarıyla sahte HOME yükseltmesi geçti; özel checkpoint skill'i ve ayarlar değişmedi |

İlk çakışma testleri düzeltme öncesinde 14 başarısız / 21 başarılı sonuç verdi.
Katalog öncesi 10 test, yeni çağrı koruması öncesi 3 ek negatif/pozitif kontrol
başarısızlığı kaydedildi. Yeni iki test dosyasında toplam **73 parametrik vaka**
bulunur. Önceden var olan assertion, skip veya kalite eşiği değiştirilmedi.

İlk tam koşu istem boyut sınırında tek hata gösterdi. Yönerge, güvenlik
talimatları korunarak kısaltıldı; eşik yükseltilmedi. Son odaklı koşu 74/74'tür.

İlk kabul koşusu 1065/27 geçti. Son incelemede başlıksız/belirsiz metadata ve
kişisel becerinin proje becerisini gölgelemesi için beş ek regresyon eklendi;
belirsiz üst öncelikli beceri alt öncelikli metadata'dan otomatik izin alamaz.

Son tam koşu: **1070 başarılı, 27 atlanan canlı test, sıfır hata/başarısızlık**;
1097 XML vaka, 172,17 saniye. macOS ARM64 / Python 3.13.9. Test edilen kaynak
özetleri koşu sonunda aynı kaldı. 68 Python dosyası Python 3.10 AST sözdizimiyle
ayrıştırıldı. Bu, yeni Windows/Linux çalıştırma kanıtı değildir.

```bash
AGENTNEXUS_LIVE=0 PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest -q -p no:cacheprovider
```

`gates.py`, `tasks.py`, `learning.py`, `verify.py`, `approvals.py`,
`fingerprint.py`, `pyproject.toml`, `uv.lock`, `AGENTS.md` ve bütün eski testler
başlangıç özetleriyle aynı kaldı. Aynı şekilde durum, kurulum ve dosya sistemi
çekirdeğine de bu çalışma yeni değişiklik eklemedi.

Kanıtlar Git tarafından yok sayılan `validation-evidence/skill-plugin-compat-2026-12-01/`
dizinindedir: kırmızı/yeşil koşular, kabul XML/log, kaynak özetleri, şablon
ölçümü, izole yükseltme ve `verification.json`.

## Sınırlar ve dağıtım

Gerçek üçüncü taraf Skill/MCP çağrısı, Superpowers veya 3D servis oturumu canlı
çalıştırılmadı. Metadata keşfi ve Python kontrolü otomatik model seçiminin
başarısını veya servisin ulaşılabilirliğini kanıtlamaz. Native Claude politikası
son yetkilidir; plugin kodu işletim sistemi kullanıcı yetkileriyle çalışır.

Kurulu eski Nexus dosyalarının güncellenmesi gerekir; yalnız Python kaynak
değişikliği eski skill hook metnini değiştirmez. Gerçek kullanıcı kurulumuna
ve global ayarlara dokunulmadı. Push, merge, release ve PyPI yayını yapılmadı.
[Desteklenen düzenler ve kullanım](EXTENSIONS.md) ayrıca belgelenmiştir.
