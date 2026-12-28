"""Çekirdek → ön yüz sözleşmesi; JSONL'de eski kayıtlar da okunabilir."""

from datetime import datetime
from typing import Annotated, Any, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field, SerializerFunctionWrapHandler, model_serializer

from openhood.core.anatomy import Anatomy
from openhood.core.instructions import SectionInfo
from openhood.messages import ImageAttachment, Message, TokenUsage, ToolCall, ToolResult, ToolSpec


class _Event(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    timestamp: datetime | None = None
    # Later additions that stay out of the record while they are None, so a session without the
    # layer that fills them is written exactly as before.
    _omit_none: ClassVar[tuple[str, ...]] = ()

    @model_serializer(mode="wrap")
    def _drop_unset(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        data: dict[str, Any] = handler(self)
        for name in self._omit_none:
            if data.get(name) is None:
                data.pop(name, None)
        return data


class TaskStarted(_Event):
    _omit_none: ClassVar[tuple[str, ...]] = ("agent_role",)
    kind: Literal["task_started"] = "task_started"
    task: str
    images: tuple[ImageAttachment, ...] = ()  # kullanıcının eklediği görseller (dosya yolları)
    provider: str | None = None  # None: sağlayıcı kaydı öncesinden kalma oturum (ChatGPT)
    model: str | None = None
    effort: str | None = None
    anatomy: Anatomy | None = None  # None: anatomi kaydı öncesinden kalma oturum
    root: str | None = None  # ajanın çalıştığı klasör (harita ağacı); eski kayıtta None
    # Harness'ın modele kendi verdiği her şeyin özeti: talimat (AGENTS.md eklenmeden) + araç
    # şemaları, sha256'nın ilk 16 hanesi. Aynı parmak izi = aynı harness ayarı; adlar ve
    # sürümler değişse de kayıtlar arası aynılık buradan doğrulanır. Eski kayıtta None.
    fingerprint: str | None = None
    # Kullanıcının yazdığı metin, harness onu değiştirdiyse (prompt_refine); yoksa None.
    request: str | None = None
    # Talimatın bölümleri (taban, katmanlar, proje, dil…): ad, kaynak, boyut. Eski kayıtta boş.
    instructions: tuple[SectionInfo, ...] = ()
    # Crew role this process ran the task as; a follow-up must keep it.
    agent_role: str | None = None


class ContextAssembled(_Event):
    """Bu adımda modele giden her şeyin birebir kopyası: mesajlar ve sunulan araç şemaları.

    "Model neyi gördü?" sorusunun cevabıdır; tahmin değil, gerçektir.

    Kayıt dosyasında tekrar yazılmaz: `reused` > 0 ise önceki bağlamın ilk `reused` mesajı
    aynen geçerlidir ve `messages` yalnız sonrasını taşır; `tools_reused` araç şemaları için
    aynısını söyler. `read_session` bunları açar; bellekteki olay hep tam kopyadır (0/False).
    """

    kind: Literal["context_assembled"] = "context_assembled"
    step: int
    messages: tuple[Message, ...]
    tools: tuple[ToolSpec, ...] = ()
    reused: int = 0
    tools_reused: bool = False


class ContextCompacted(_Event):
    """Konuşma özetle değiştirildi (`compaction` katmanı); bundan sonraki geçmiş `messages`.

    Özet çağrısı önceki bağlamın birebir devamıdır (önbellek öneki), bu yüzden ayrıca
    `ContextAssembled` yazılmaz; çağrının kendisi `focus` ve önceki bağlamdan çıkar.
    `messages` talimat hariç yeni geçmiştir: özet mesajı + korunan son kullanıcı mesajları.
    Resume için gereklidir; sonrasında bağlam olayı yoksa geçmiş buradan kurulur.
    """

    _omit_none: ClassVar[tuple[str, ...]] = ("provider", "model")
    kind: Literal["context_compacted"] = "context_compacted"
    step: int  # 0: tur dışında (elle `/compact`)
    trigger: Literal["auto", "manual", "overflow"]
    tokens_before: int  # sağlayıcı sayımı varsa o, yoksa tahmin
    tokens_after: int  # tahmin
    summary: str
    focus: str = ""
    messages: tuple[Message, ...] = ()
    duration_seconds: float | None = Field(default=None, ge=0)
    usage: TokenUsage | None = None
    cost_usd: float | None = Field(default=None, ge=0)
    # Model that wrote the summary (`model_roles` may use another than the main model).
    provider: str | None = None
    model: str | None = None


class ModelStarted(_Event):
    kind: Literal["model_started"] = "model_started"
    step: int


class ModelTextDelta(_Event):
    """Kısmi kullanıcı metni; tamamlanma/başarı veya token sayımı değildir."""

    kind: Literal["model_text_delta"] = "model_text_delta"
    step: int
    text: str


class ModelReasoningDelta(_Event):
    """Sağlayıcının gösterdiği düşünce metninin parçası; tamamı ModelReplied.reasoning'dedir."""

    kind: Literal["model_reasoning_delta"] = "model_reasoning_delta"
    step: int
    text: str


class ModelReplied(_Event):
    _omit_none: ClassVar[tuple[str, ...]] = ("provider", "model", "side")
    kind: Literal["model_replied"] = "model_replied"
    step: int
    text: str
    tool_calls: tuple[ToolCall, ...] = ()
    duration_seconds: float | None = Field(default=None, ge=0)
    first_text_seconds: float | None = Field(default=None, ge=0)
    usage: TokenUsage | None = None
    reasoning: str = ""  # sağlayıcının gösterdiği düşünce özeti; gizli düşünce değildir
    # Aynı sağlayıcıya geri gönderilecek imzalı bloklar (ör. Claude düşünce imzaları).
    # Oturum kaydından devam ederken gereklidir: araç turu yarıda kesilip yeniden
    # açıldığında sonraki istek bu bloğu istemezse sağlayıcı 400 döner.
    provider_data: dict[str, Any] | None = None
    # Bu çağrının maliyeti (USD, llm/pricing.py); fiyat bilinmiyorsa None, eski kayıtta yok.
    cost_usd: float | None = Field(default=None, ge=0)
    # Bu çağrıyı hangi (sağlayıcı, model) cevapladı; routing olmadan Agent'ın sabit
    # değeriyle aynı, eski kayıtta yok. Adım başına yönlendirme ölçülebilir olsun diye var.
    provider: str | None = None
    model: str | None = None
    # True: a call of an isolated job (design_guide), not a reply of the conversation. It carries
    # the usage and cost so every total sees it; nothing replays it into the history.
    side: bool | None = None


class PermissionRequested(_Event):
    """İzin katmanının "sor" dediği an; devam etmek için ön yüzün cevabı (asend ile) beklenir.

    Cevapsız geçilirse (örn. eski bir tüketici hâlâ `async for` kullanıyorsa) güvenli
    taraf seçilir: araç reddedilmiş sayılır.
    """

    kind: Literal["permission_requested"] = "permission_requested"
    call: ToolCall
    summary: str = ""  # aracın kendi anlatımı: "notes.txt", "$ pytest -q"


class QuestionAsked(_Event):
    """Model `ask_user` ile kullanıcıya soru sordu; cevap (metin) ön yüzden `asend` ile gelir.

    Cevapsız geçilirse (tek görevlik koşu, eski tüketici) model varsayımla devam eder.
    Cevabın kendisi aynı çağrının `ToolFinished` sonucundadır.
    """

    kind: Literal["question_asked"] = "question_asked"
    step: int
    call_id: str
    question: str
    options: tuple[str, ...] = ()
    # True while a guided process (design_guide) is asking: front ends ask it even in bypass mode.
    guided: bool | None = None
    # One line saying why a guided question is asked; front ends show it apart from the question.
    why: str | None = None
    _omit_none: ClassVar[tuple[str, ...]] = ("guided", "why")


class Steered(_Event):
    """Kullanıcı tur sürerken araya bir mesaj soktu; metin bu adımın başından beri geçmişte.

    Ön yüz metni `Agent.steer()` ile verir. Ajan bir sonraki adıma geçmeden önce onu
    `UserMessage` olarak geçmişe ekler ve bu olayı yayınlar; aynı adımın
    `ContextAssembled`'ı metni zaten taşır. Tur mesajı almadan biterse ön yüz onu
    sıradaki tur olarak başlatır.
    """

    kind: Literal["steered"] = "steered"
    step: int
    text: str
    images: tuple[ImageAttachment, ...] = ()  # kullanıcının araya soktuğu görseller


class PromptRefined(_Event):
    """`prompt_refine` katmanı mesajı yeniden yazdı; hangisi gitsin, ön yüz `asend` ile söyler.

    Turdan önce gelir (TaskStarted'dan önce): gönderilecek metin henüz belli değildir. Ön yüz
    seçilen metni yollar; cevapsız geçilirse (-p, eval, web) İngilizce sürüm gider.
    """

    kind: Literal["prompt_refined"] = "prompt_refined"
    original: str
    refined: str  # kullanıcının dilinde
    english: str


class ToolStarted(_Event):
    """Araç çalışmaya başladı. `category` ve `summary` telemetri içindir, modele gitmez."""

    kind: Literal["tool_started"] = "tool_started"
    call: ToolCall
    category: str | None = None  # read, search, write, exec, network, plan; eski kayıtta None
    summary: str = ""  # ne yapacak: "README.md · satır 1–40"


class ToolFinished(_Event):
    """Araç bitti. `outcome` sonucun kısa özeti ("40 satır", "çıkış kodu 1"),
    `details` aracın ölçümleri (satır, bayt, çıkış kodu, plan adımları...).

    `result` modele gidendir (harness notları ve kesme dahil). Çıktı sınırı
    sonucu kestiyse aracın döndürdüğü tam metin `full_content`'tedir.
    """

    kind: Literal["tool_finished"] = "tool_finished"
    call: ToolCall
    result: ToolResult
    duration_seconds: float | None = Field(default=None, ge=0)
    category: str | None = None
    summary: str = ""
    outcome: str = ""
    details: dict[str, Any] = {}
    full_content: str | None = None  # yalnız kesildiyse dolu; eski kayıtlarda yok


class CodeBlocksSaved(_Event):
    """Seviye 0: harness, modelin cevabındaki adlı kod bloklarını dosyaya yazdı.

    Bunu model değil harness yapar; araç çağrısı gibi gösterilmez.
    """

    kind: Literal["code_blocks_saved"] = "code_blocks_saved"
    step: int
    saved: tuple[str, ...] = ()
    rejected: tuple[str, ...] = ()  # çalışma dizini dışı ya da klasör
    unnamed: int = 0  # yolu olmayan, yazılmayan bloklar


class HarnessIntervened(_Event):
    """Bir harness katmanı modelin akışına karıştı (ör. takılma uyarısı).

    Modelin kendi kararı değildir; harness'ın payını ölçmek için her müdahale
    ayrı kayda geçer. `layer` Anatomy'deki katmanın adıdır.
    """

    _omit_none: ClassVar[tuple[str, ...]] = ("data",)
    kind: Literal["harness_intervened"] = "harness_intervened"
    step: int
    layer: str
    # "warn": çağrı çalıştı, sonuca not eklendi · "block": çağrı çalıştırılmadı ·
    # "truncate": sonucun ortası kesildi, modele söylendi (output_limit)
    action: str
    summary: str
    call_id: str | None = None
    # Structured fields of the decision, when the layer has more than a sentence to say
    # (`model_roles`: role, tier, model, quota, reason).
    data: dict[str, Any] | None = None

    @property
    def is_intervention(self) -> bool:
        """False for the pre-turn checkpoint: it records state, the model sees nothing of it."""
        return self.layer != "checkpoint"


class SubagentPart(_Event):
    """A delegated part started, moved on or ended. Each event carries the whole picture so far;
    a part is one launch (`part_id`) of the `agent` call `call_id`."""

    kind: Literal["subagent_part"] = "subagent_part"
    step: int  # parent step during which this was published
    part_id: str
    call_id: str
    phase: Literal["started", "progress", "done", "failed", "stopped"]
    role: str
    title: str
    harness: str
    background: bool = False
    provider: str | None = None  # None: not known (yet), or another harness
    model: str | None = None
    effort: str | None = None
    tool: str = ""  # the child's current tool
    action: str = ""  # what it is doing, from the child's tool describe
    steps: int = 0
    cost_usd: float | None = None  # so far
    tokens: int | None = None  # so far
    result: str = ""  # one line, once it ended
    subtype: str = ""  # success | error | step_limit | stopped..., once it ended
    denials: tuple[str, ...] = ()  # tools the child was refused


class TaskFinished(_Event):
    """done yalnız modelin araç istemeyi bıraktığıdır; test başarısı değildir."""

    kind: Literal["task_finished"] = "task_finished"
    reason: Literal["done", "step_limit", "error", "cancelled"]
    steps: int
    duration_seconds: float | None = Field(default=None, ge=0)
    error: str | None = None


Event = Annotated[
    TaskStarted
    | ContextAssembled
    | ContextCompacted
    | ModelStarted
    | ModelTextDelta
    | ModelReasoningDelta
    | ModelReplied
    | PermissionRequested
    | QuestionAsked
    | PromptRefined
    | Steered
    | ToolStarted
    | ToolFinished
    | CodeBlocksSaved
    | HarnessIntervened
    | SubagentPart
    | TaskFinished,
    Field(discriminator="kind"),
]
