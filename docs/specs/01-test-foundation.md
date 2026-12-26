# Şartname 01: Test altyapısı

Durum: **onaylandı (26 Aralık 2026)**

## Amaç

Testleri net gruplara ayırmak ve gerçek PostgreSQL'e karşı çalışan ilk testleri eklemek. Bugün 239 testin hepsi fake'lerle çalışıyor. Staging environment'ımız olmadığı için asıl güvencemiz integration testler olacak.

## Gruplar

| Grup | Klasör | Docker | Ne zaman çalışır |
|---|---|---|---|
| Unit | `tests/unit/` | Gerekmez | Local, her değişiklikte |
| Architecture | `tests/architecture/` | Gerekmez | Unit testlerle birlikte |
| Integration | `tests/integration/` | Gerekir | Local, istenince |

- Mevcut testler `git mv` ile taşınır. Sadece import'lar ve path'ler değişir, testin neyi kontrol ettiği değişmez.
- Marker'ları (`unit`, `architecture`, `integration`) `conftest.py` klasöre göre verir, dosyalara elle yazılmaz.
- Komutlar: `poe test` (unit + architecture), `poe test-integration`, `poe test-all`.
- **CI şimdilik yok.** Hiçbir test grubu GitHub'da otomatik çalışmaz. Architecture testlerini CI'a eklemek sonraki iş.

## Ortak test altyapısı

En önemli kural: **bir şey değişince testlerde tek bir yer değişmeli.** Örneğin authentication değişirse tek bir metot güncellenir, bütün testler uyum sağlar.

- Ortak kod `tests/shared/` altında durur ve gruplar arasında paylaşılır:
  - **Auth:** login olmuş user ve admin ile istek atan client. Token veya user bilgisinin nasıl kurulduğunu yalnızca burası bilir.
  - **Test data:** user, chat session, message ve agent run oluşturan metotlar. Mantıklı default'ları vardır, test yalnızca kendisi için önemli alanı verir.
  - **Fakes:** LLM, broker, Redis gibi dış parçaların tek fake'i. Mevcut `tests/agent/fakes.py` buraya taşınır.
  - **Containers ve database:** container başlatma, migration, temiz database verme.
- Testler token, header, user row'u veya container kurulumunu kendileri yazmaz.
- İstisna: bir parçanın kendisini test eden dosyalar (örneğin token doğrulama testleri) o parçayı doğrudan kullanabilir.
- Mevcut testlerde aynı kurulum kodu tekrar ediyorsa ortak metoda çekilir, assertion'lar değişmez.
- Sadece ihtiyaç duyulan yazılır. "Belki lazım olur" diye metot eklenmez.

## Architecture kuralları

Düz pytest + `ast`, yeni library yok. Hata mesajı kuralı bozan her dosyayı ve import'u listeler.

1. `core` yalnızca `core`'u import eder.
2. Adapter'lar yalnızca `core`'u import eder, bir adapter başka adapter'ı import etmez.
3. Feature'lar `main` veya `workers`'ı import etmez.
4. `agent` dışından kimse `agent/internal`'ı import etmez.
5. Concrete step, tool, category ve guard'ları yalnızca `registration.py` import eder.
6. Step'ler adapter, database veya repository import etmez.
7. FastAPI yalnızca router'larda, `auth/dependencies.py`'de ve `main.py`'de kullanılır.
8. `src` içinde `core/config.py` dışında `os.getenv` / `os.environ` yok.
9. `core.database` yalnızca model ve repository'lerde kullanılır.
10. Feature'lar arasında import cycle yok.

İlk 8 kural bugün geçiyor. Bilinen istisnalar, sebebiyle birlikte açık bir listede durur: `agent/internal/session_setup.py` ve `chat/router.py` (kural 9), `agent` <-> `chat` (kural 10, `architecture.md` bölüm 14). Bu liste büyümez, yalnızca küçülür.

## Integration kurulumu

- Python için Testcontainers. Random port kullanır, container'lar test bitince silinir.
- Test run başına bir PostgreSQL 16 container'ı. Migration'lar bir template database'e bir kez uygulanır, her test modülü hızlı bir kopya alır.
- Docker kapalıysa testler sebebi yazılarak skip edilir.
- Testler internete veya gerçek LLM'e çıkmaz. LiteLLM, SearXNG, Crawl4AI ve Zitadel testler için başlatılmaz.
- Testler geliştirme database'ine asla bağlanmaz.

## Senaryolar

Bölüm A, yalnızca PostgreSQL (bu işin kapsamı):

1. Boş database head'e migrate edilir. Model'ler ile migration'lar arasında fark yoktur.
2. İki worker aynı run'ı claim eder: yalnızca biri alır.
3. Aynı chat'e aynı anda iki message gelir: bir run, bir conflict error, bir kayıtlı user message.
4. Lease'i dolan run'ı sweep yeniden kuyruğa alır, lease'i geçerli olan run'a dokunmaz.
5. Claim'ini kaybetmiş eski worker kayıt yapmaya çalışır: error alır, hiçbir şey yazılmaz.
6. Aynı anda iki sweep çalışır: hiçbir run iki kez publish edilmez.
7. Son checkpoint: status, recommendations, assistant message ve journal ya birlikte kaydedilir ya hiç kaydedilmez.
8. Yeni bir user'ın ilk iki isteği aynı anda gelir: tek user row'u oluşur, error olmaz. Bugün fail etmesi bekleniyor. Önce testle doğrulanır, sonra `session_setup.py` düzeltilir.

Bölüm B, sonraki iş: gerçek Redis üzerinden SSE ve API -> RabbitMQ -> worker akışı (fake LLM ile). Redis ve RabbitMQ container'ları o zaman eklenir.

## Bitti sayılması için

- Mevcut 239 testin hepsi yeni yerlerinde çalışır ve geçer.
- Architecture kuralları ve Bölüm A geçer, container'ın memory kullanımı ölçülür.
- `docs/architecture.md` yeni path'leri, komutları ve ortak altyapının nasıl kullanılacağını kısaca anlatır.
