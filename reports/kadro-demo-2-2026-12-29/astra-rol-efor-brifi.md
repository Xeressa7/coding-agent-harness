Astra, Openhood'un "model advise" ekranında bir kadro önerisini bağımsız ve sert bir gözle eleştirmeni istiyoruz. Özellikle **gerekçe metinleri**, **model dağılımı** ve **efor (effort) dağılımı** problemli mi, kurallarımız nerede tutarsız, nasıl düzeltmeliyiz? Türkçe, net, madde madde; en fazla ~1.000 kelime.

## 1. Mekanizma (mevcut kod/prompt)
- Kullanıcı ChatGPT (Plus) + OpenCode Go (Go) bağlı; mevcut ana model `opencode-go/glm-5.3#high`.
- `POST /api/crew/propose` öneriyi **mevcut ana modele** yaptırır (şu an glm-5.3). Kod model seçmez; aday listesini hazırlar, öneriyi model döndürür (`core/crew_proposal.py`, prompt `prompts/crew_proposal.md`).
- Prompt'un rol tanımları:
  - main/lider: böler, delege eder, sonuçları birleştirir, komutları koşar; işin ~1/10'u, az ama kritik çağrılar.
  - worker: kodu yazar; ~1/2.
  - researcher: repoyu okur/arar; çok okur az yazar; ~1/5.
  - designer: ekran görüntülerine bakar, görüntü girdisi alabilmeli; ~1/10.
  - reviewer: işçinin yazdığını kontrol eder; ~1/10. "Choose it after the worker and from another model family, so that it thinks differently."
- Prompt kuralları:
  - "The user can use only the models listed below. You judge; the numbers are information, and only 'NOT FOR' forbids a choice."
  - Kota: "~N tasks a month", "tasks left before reset"; ayda ~100 iş varsayımı; rol işin 1/10'uysa ~10 kat ileri gider.
  - Kota okunamayan sağlayıcıda "uses Nx of plan" gösterilir; "Plus planı küçüktür, pahalı modeller dayanmayabilir; seçersen gerekçe sınırın dayanıp dayanmayacağını söylesin."
  - "Reason: iki kısa cümle, runner-up'ı ve neden kaybettiğini söyle; listeye dayan; 'en iyisi/en zekisi' deme; sadece input, context, kota, relative cost, açıklama, çıkış tarihi; düşük/gizli bilgi uydurma; plan bilinmiyorsa tahmin etme."
  - **Effort hakkında hiçbir yönlendirme yok**: sadece JSON'da `"effort": "<modelin listelediği effort ya da null>"` deniyor; hangi rolde hangi effort seçileceğine dair kural yok. Aday listesinde OpenCode/ChatGPT'nin bazı modellerinde effort listesi boş görünüyor; yine de öneride high/low/medium atanıyor.
- Kodun sert kısıtı `fact_against`: training, not_included, kota <5, designer'da görüntü yok. **reviewer için tek kural: işçiyle aynı model ailesi olamaz.** Liderle/ana modelle (veya kodu yazan modelle) aynı aile olmasını engelleyen kural yok. Öneriyi yapan model de mevcut ana model; yani kendi kendini lider/denetçi seçebiliyor.
- ChatGPT tarafı: 9 GPT modeli de aday listesinde `main` ve `reviewer` için `suitable: true`; ama ChatGPT Plus kotası okunamıyor (`tasks_per_month: null`), "uses Nx of plan" bilgisi veriliyor (önerideki gerekçelere göre Astra 76x, Sol 19x). OpenCode Go modellerinde aylık ~iş sayısı var.

## 2. Gerçek öneri (ikinci kez üretildi; ilk öneri de benzerdi)
Öneren: `opencode-go/glm-5.3`, maliyet $0,0512. Roller:

| Rol | Model | Effort | Aylık ~iş | Gerekçe (birebir) |
|---|---|---|---:|---|
| Lider | opencode-go/glm-5.3 | high | 83 | "Liderliği, karmaşık projeleri baştan sona götürdüğü belirtilen GLM 5.3'e verdim; işin yalnızca onda birini yapacağı için bu ayki 24 görevlik hakkı yeter, üstelik aylık sınır yedi saat içinde yenileniyor. En yetenekli model olarak gösterilen GPT 6.3 Astra da olabilirdi ama ChatGPT planın Plus ve o model sınırı 76 kat hızlı tüketir." Yedek: chatgpt/gpt-6-luna#high — "Sınırı bir kat hızla tüktüğü için Plus planda yedek olarak uzun süre dayanır." |
| İşçi | opencode-go/muse-ember-1.1 | high | 450 | "Kodun yarısını yazacak işçiye Muse Ember 1.1'i verdim; yoğun iş akışları ve kod alt görevleri için yapılmış, 135 görevlik kalan hakkı yarım iş yüküne bol bol yetiyor. Tencent'in Hy4.1 flash'ı da olabilirdi ama tanımı daha çok günlük işlere dönük." |
| Araştırmacı | opencode-go/subq-savant-1.5 | low | 295 | "Çok okuyup az yazan araştırmacıya SubQ Savant 1.5'i seçtim; tek istekte dört kat daha uzun metin okuyabildiği için depoyu taramaya en uygun. DeepSeek'in flash modeli de olabilirdi ama aynı anda daha azını okuyabiliyor." |
| Tasarımcı | chatgpt/gpt-6.1-terra | medium | ? (kota okunamıyor) | "Ekran görüntülerine bakacak tasarımcıya görsel anlamada üstün olduğu belirtilen GPT 6.1 Terra'yı verdim; işin onda birini yapacağı için Plus planındaki sınır yetecektir. Qwen 3.7 Plus da olabilirdi ama tanımı görüntülerden çok planlamaya dönük." Yedek: opencode-go/qwen3.7-plus, effort null — "Görsel analiz için uygun, hakkı da belli bir yedek." |
| Denetçi | opencode-go/glm-5.3 | high | 83 | "Denetçiyi, işçi olan Meta'nın Muse'ünden farklı düşünsün diye başka üreticiden seçtim: GLM 5.3 karmaşık kod işlerine yatkın ve onda birlik iş için hakkı rahat yeter. GPT 6.2 Sol da olabilirdi ama Plus planında sınırı 19 kat hızlı tüketir, yetmeyebilir." |

## 3. Aday gerçekleri (öneri anında görünen)
OpenCode Go (bazıları):
- hy4-flash 849 iş/ay, 1M ctx, görsel; açıklama "everyday agent and productivity tasks"
- muse-ember-1.1 450 iş/ay, 1M ctx, görsel+video; "efficient reasoning model for high-volume agent work: tool calls, coding subtasks, routing, extraction..."
- deepseek-v4.1-flash 407 iş/ay, 1M ctx, görsel; "improved long-horizon agentic tasks, computer use, project building"
- subq-savant-1.5 295 iş/ay, **4M ctx**, görsel; "long-context reasoning model that reads up to 4M tokens in one request..."
- glm-5.3-flash 223 iş/ay, 1M ctx, görsel+video; "efficient coding and long-horizon agent tasks"
- qwen3.8-flash 126 iş/ay, 1M ctx, görsel+video; "vision-language model for visual reasoning, documents, agent tasks"
- qwen3.7-plus 84 iş/ay, 1M ctx, görsel+video; "visual analysis, planning, tool use"
- glm-5.3 83 iş/ay, 1M ctx, **görsel yok**; effort seçenekleri low/high/max; "Flagship GLM model for long-horizon coding, agents, complex project delivery"
- claude-haiku-5-5 73 iş/ay, görsel; "Fast Claude... lightweight agents"
- gpt-6-luna (opencode-go) 73 iş/ay, 1.05M ctx, görsel; "OpenAI's most efficient model for focused, high-volume tasks"
- deepseek-v4-pro 16 iş/ay; görsel yok; "Flagship DeepSeek..."
- qwen4-max 6 iş/ay; görsel+video; "Flagship multimodal... frontend design..."
ChatGPT: 9 model (gpt-5.6-luna, gpt-6-astra, gpt-6-luna, gpt-6-sol, gpt-6.1-sol, gpt-6.1-terra, gpt-6.2-astra, gpt-6.2-sol, gpt-6.3-astra) — hepsi main/reviewer uygun, hepsi görsel, context 922k, aylık kota okunamıyor; relative plan tüketimi gerekçelerde 76x/19x/1x. Tüm OpenCode Go modellerinde `efforts` listesi pratikte boş görünüyor (sadece glm-5.3'te low/high/max var); proposed effort'lar yine de atanıyor.

## 4. Kullanıcının tepkisi / bizim sorularımız
Kullanıcı: "reasoning seçimleri çok tutarlı değil; araştırma için SubQ Savant seçilmesindeki gerekçe problemli; model dağılımı ve effort dağılımı da problemli." Biz taraf tutmadan soruyoruz:

1. **Gerekçe metinleri:** Bu beş reason'ı tek tek eleştir: hangileri kendi prompt kurallarımızı ihlal ediyor (kanıtsız "en yetenekli/üstün" iddiası, runner-up'a haksızlık, kota mantığı, "yetecektir" kesinliği, yazım hataları, iç çelişki, kendi kendini seçme)? Özellikle araştırmacı gerekçesindeki "4M context = daha uygun" mantığı geçerli mi, yoksa zayıf bir proxy mi? Her rol için daha iyi bir gerekçe nasıl yazılır?
2. **Model dağılımı:** Lider=GLM-5.3, İşçi=Muse Ember, Araştırmacı=SubQ Savant, Tasarımcı=GPT Terra, Denetçi=GLM-5.3 (liderle aynı; GPT modelleri sadece tasarımcıda). Bu dağılım mantıklı mı? Reviewer'ın işçiden farklı olması yetiyor mu; kodu yazan liderle aynı olması problem değil mi? Öneriyi yapan modelin kendi kendini seçmesi nasıl ele alınmalı? ChatGPT Plus kotası okunamazken GPT modellerini yalnız tasarımcıya vermek doğru mu? Gerçek bir "ideal dağılım" bu bağlantı/plan setiyle ne olurdu (model+effort)?
3. **Effort dağılımı:** Prompt effort hakkında hiçbir şey söylemiyor; model high/high/low/medium/high atamış. Bu dağılım savunulabilir mi? Model advise effort seçmeli mi, yoksa sağlayıcı varsayılanı mı? Rol bazlı sabit policy mi (ör. reviewer high, researcher low/medium, worker high), görev riskine göre mi, yoksa kullanıcıya mı bırakılmalı? Verilen örnekte (tek bütüncül Go bug fix + test + inceleme) hangi rol hangi effort olmalı?
4. **Kurallar/mimari:** `crew_proposal.md` ve aday filtresinde ne değişmeli? (ör. reviewer hem işçiden hem liderden farklı aile; effort policy; reason şeması; "iddia etme, listedeki alanı kanıt göster"; self-selection açıklaması; kota okunamayan planlarda role göre risk; GPT'ye "uses Nx" cezası vs gerçek kota; aday listesinde effort boş görünmesi bug'ı). Öncelik sırası ne olmalı?
5. Bize katılmadığın nokta: kullanıcının bu eleştirisi haklı mı, abartılı mı? "İyi bir crew önerisi" bu koşullarda nasıl görünürdü? Gerekirse kendi örnek tabloni ver (rol, model, effort, kısa gerekçe).

Kısa tutma; özellikle metin eleştirisi ve somut kural değişiklikleri istiyoruz.
