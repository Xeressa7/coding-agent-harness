# Sunum akışı

> Eski akış. Güncel sunum için: [`sunum/2026-12-16-demo.md`](sunum/2026-12-16-demo.md).

Hocaya canlı demo için adım adım plan. Hedef: `openhood serve` ile tarayıcıda sohbet,
yanında `openhood watch` ile canlı panel; ücretsiz ve internetsiz (Ollama, yerel).

## Hazırlık (sunumdan önce)

```sh
ollama list   # qwen2.5-coder:7b (ya da :3b) kurulu olmalı
uv run pytest -q   # 412 passed, 1 skipped bekleniyor
```

İki terminal açık tutulacak: biri `serve`, biri `watch` için.

## Canlı akış

1. **Terminal 1 — tarayıcıda sohbet:**

   ```sh
   uv run openhood serve -m ollama/qwen2.5-coder:7b --effort medium
   ```

   `http://127.0.0.1:8765` tarayıcıda açılır (komut bunu otomatik yapmaz; `--demo`
   vermediğimiz için gerçek yerel modelle konuşuruz).

2. **Terminal 2 — canlı panel:**

   ```sh
   uv run openhood watch
   ```

   Tarayıcıda ikinci bir sekme açılır; `serve` bağlantısı başladığı an burada bir
   kayıt belirir, **Akış** defteri canlı akar.

3. **Örnek görev** (tarayıcıdaki sohbete yazılır): küçük, dosya okuyup küçük bir
   düzenleme yapan bir şey, örn.

   > `README.md` dosyasının ilk satırını oku ve bana söyle.

   Bu modelle (qwen2.5-coder:7b, Ollama) iki şey canlı görülebilir, ikisi de bu
   sürümde düzeltildi:

   - **Düşünme parametresi:** `--effort` seçiliyken bu model "thinking"
     desteklemediği için Ollama 400 döner; openhood bunu modele hiç göstermeden,
     `effort` olmadan bir kez sessizce yeniden dener (`llm/chat_completions.py`).
     Panelde bir şey görünmez — tam da beklenen budur (kullanıcıya hiç yansımaz).
   - **Düz metin araç çağrısı:** model zayıfsa `read_file` çağrısını yapılandırılmış
     alana değil cevap metnine JSON olarak yazabilir. Bu durumda **watch** panelinin
     Akış defterinde `Araç çağrısı yakalandı · tool_call_fallback` satırı belirir —
     openhood'ın bunu yakalayıp gerçek bir araç çağrısı gibi çalıştırdığının kanıtı
     (`core/tool_call_fallback.py`; `bash` anatomisinde varsayılan açık).

4. Panelde **Dosyalar** sekmesine geçip hangi dosyaya dokunulduğunu, **Akış**
   defterinde adım adım model/araç sürelerini göstermek sunuma iyi gider.

## Masaüstü uygulaması (Openhood.exe)

Tarayıcı ve terminal yerine tek pencerede aynı ajan (Electron + React, Python tarafı sidecar).
Derleme: `uv run pyinstaller packaging/Sidecar.spec --noconfirm`, sonra `desktop-ui` içinde
`npm run pack`, çıktı `desktop-ui/release/win-unpacked/Openhood.exe`. Python kurulu olmayan
makinede de açılır. Model olarak `opencode-go/glm-5.3` ile denendi (Ayarlar > Model).

**Önerilen sıra (5 dakika):**

1. **Ana sayfa:** bir proje klasörü seç, görevi yaz. "Projeyi analiz et" gibi açık bir
   görev iyi gider. Üstte token ve maliyet etiketi canlı artar.
2. **Çalışma alanı:** ortada sohbet ve aşamalar, sağda Durum, Plan, Dokunulan dosyalar.
   Ajan dosya yazmak isteyince izin kutusu çıkar ve diff'i gösterir. İzin vermeden
   hiçbir şey yazılmaz.
3. **Değişiklikler düğmesi:** sohbetin yanında diff paneli açılır, dosya dosya Kabul et
   ya da Reddet. Reddedince dosya görevden önceki haline döner.
4. **Terminal:** ajanın çalıştırdığı komutlar ve arka plan işleri. Altta kendi komutunu
   yazabilirsin. Ajandan ayrıdır, modele ve oturum kaydına girmez. Uzun işler için
   **Arka planda** düğmesi var.
5. **Dosyalar:** proje ağacı, önizleme ve git geçmişi. Yalnız okunur.
6. **Özelleştirme:** ajanın gördüğü skill'ler, talimat dosyaları ve kancalar.
7. **Kenar çubuğu:** oturumlarda arama, duruma göre gruplar (Senden bekliyor, Çalışıyor,
   Boşta), sağ tıkla sabitleme.

![Değişiklik paneli](gorseller/masaustu-degisiklik-paneli.png)

![Dosyalar](gorseller/masaustu-dosyalar.png)

![Özelleştirme](gorseller/masaustu-ozellestirme.png)

![Terminal](gorseller/masaustu-terminal.png)

**Dürüst sınırlar** (sorulursa):

- Güvenlik: ajan yazmadan önce her seferinde sorar, anahtarlar ve token'lar komutlara
  geçmez, bir oturum başka oturumun bağlamına dokunmaz.
- MCP listesi yok, çünkü projede MCP desteği yok. Boş bir liste göstermek sahte olurdu.
- Dosyalar ve Git geçmişi geri yükleme yapmaz.
- Elle deneme listesi: `docs/masaustu-elle-deneme.md`.

## Yedek plan (bağlantı ya da model sorunu olursa)

- `uv run openhood demo --tui` — tamamen sahte modelle, hiç ağ/sağlayıcı çağrısı
  yapmadan aynı arayüzü gösterir. Önceden bir kere çalıştırılıp denenmesi önerilir.
- Önceden kaydedilmiş bir oturumu tekrar oynatmak için: sunumdan önce bir kez
  `serve`/`chat` ile gerçek bir görev çalıştırıp kaydı not edin
  (`~/.openhood/sessions/<proje>/...jsonl`), sonra:

  ```sh
  uv run openhood replay <kayıt>.jsonl
  ```

  Bu da ağ gerektirmez, terminalde adım adım o koşuyu yeniden gösterir.

## Hata durumunda okunması gereken yer

Bir görev gerçekten hata ile biterse (TUI'de "Hata: …" satırı, sade akışta aynı
satır) — ayrıntı her zaman oturum kaydında (`.jsonl`) ve `openhood inspect
<kayıt>.jsonl --open` ile açılan HTML raporunda da durur.
