"""Anatomy: harness'ın hangi katmanlarının açık olduğunu söyleyen tek ayar.

Her katman tek bir alandır; katmanı sökmek o alanı değiştirmektir. Hazır
paketler (preset) katman merdiveninin basamaklarıdır: `raw` seviye 0, yani
araçsız ham model; `files` seviye 1, dosya araçları ve plan; `bash` seviye 2,
komut çalıştırma; `full` seviye 3, web erişimi. Her koşu kendi anatomisini
kaydına yazar; deney sonucu hangi kombinasyondan geldiğini söyler.

Varsayılan paket `bash`tır: komut çalıştırabilir, izin katmanı her yazma ve komut
çağrısını sorar. Ağ aracı (`fetch_url`) yalnız `full`da vardır, açıkça seçilmelidir.
`raw` hiçbir ince katman taşımaz (AGENTS.md dahil): taban ölçümü çıplak modeldir.
"""

import re
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, SerializerFunctionWrapHandler, model_serializer

from openhood.core.permissions import WRITER_ROLES, RolePolicy
from openhood.environments.local import LocalEnvironment
from openhood.tools.ask_user import AskUser
from openhood.tools.base import Tool, ToolRegistry
from openhood.tools.bash import Bash
from openhood.tools.delete_file import DeleteFile
from openhood.tools.edit_file import EditFile
from openhood.tools.fetch_url import FetchUrl
from openhood.tools.file_state import FileTracker
from openhood.tools.glob import Glob
from openhood.tools.jobs import JobOutput, JobStop
from openhood.tools.list_dir import ListDir
from openhood.tools.read_file import ReadFile
from openhood.tools.search import Search
from openhood.tools.skill import SkillTool, discover_skills
from openhood.tools.subagent import Launch, PartIdentity, agent_depth, agent_tools
from openhood.tools.subagent_harnesses import SubagentResult
from openhood.tools.subagent_progress import PartFeed
from openhood.tools.update_plan import UpdatePlan
from openhood.tools.write_file import WriteFile

ToolName = Literal[
    "read_file",
    "list_dir",
    "search",
    "glob",
    "write_file",
    "edit_file",
    "delete_file",
    "update_plan",
    "bash",
    "job_output",
    "job_stop",
    "fetch_url",
]

# Araç kurucuları: (çalışma dizini, anatomi, ortam, oturum izleyicisi). Ortam bir kayıt defterinde
# tektir: bash'in başlattığı arka plan işini job_output aynı iş tablosundan okur. İzleyici her
# kayıt için tazedir: aynı projede iki oturum birbirinin okumasını paylaşmaz.
_TOOL_FACTORIES: dict[
    ToolName, Callable[[Path, "Anatomy", LocalEnvironment, FileTracker], Tool[Any]]
] = {
    "read_file": lambda root, a, env, tracker: ReadFile(
        root=root, tab_prefix=a.tool_guidance, tracker=tracker
    ),
    "list_dir": lambda root, a, env, tracker: ListDir(root=root),
    "search": lambda root, a, env, tracker: Search(root=root, has_glob="glob" in a.tools),
    "glob": lambda root, a, env, tracker: Glob(root=root),
    "write_file": lambda root, a, env, tracker: WriteFile(root=root, tracker=tracker),
    "edit_file": lambda root, a, env, tracker: EditFile(
        root=root, show_region=a.tool_guidance, tracker=tracker
    ),
    "delete_file": lambda root, a, env, tracker: DeleteFile(root=root),
    "update_plan": lambda root, a, env, tracker: UpdatePlan(),
    "bash": lambda root, a, env, tracker: Bash(
        env,
        root=root if a.persistent_cwd else None,
    ),
    "job_output": lambda root, a, env, tracker: JobOutput(env.jobs),
    "job_stop": lambda root, a, env, tracker: JobStop(env.jobs),
    "fetch_url": lambda root, a, env, tracker: FetchUrl(),
}
_BASH_TOOLS: tuple[ToolName, ...] = ("bash", "job_output", "job_stop")
_WRITE_TOOLS: tuple[ToolName, ...] = ("write_file", "edit_file", "delete_file")
_FILE_TOOLS: tuple[ToolName, ...] = (
    "read_file",
    "list_dir",
    "search",
    "glob",
    "write_file",
    "edit_file",
    "delete_file",
    "update_plan",
)


class Anatomy(BaseModel):
    """Açık katmanların listesi; kayda girer, bu yüzden değiştirilemez."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    tools: tuple[ToolName, ...] = ()
    prompt: Literal["agent", "raw"] = "agent"  # prompts/ altındaki talimat dosyası
    save_code_blocks: bool = False  # seviye 0: cevaptaki adlı kod blokları dosyaya yazılır
    loop_guard: bool = False  # takılma uyarısı (core/guards.py)
    output_limit: bool = True  # uzun araç çıktısının ortası kesilir (core/context.py)
    agents_md: bool = True  # AGENTS.md sistem talimatına eklenir (core/project_context.py)
    memory: bool = False  # agent-context hafızası: harita + dosyaya dokununca not (ctx)
    test_guard: bool = False  # eski testten doğrulama eksilince not (core/guards.py)
    narrow_scope: bool = False  # talimata "en dar yerde düzelt, testler sözleşmedir" (prompts/)
    context_prune: bool = False  # eşik aşınca eski araç sonuçları not olur (core/pruning.py)
    # bash'te `cd` sonraki komuta taşınır (tools/bash.py). Alanın varsayılanı kapalı: bu alan
    # yokken yazılmış kayıtlar o koşuların gerçeğini ("her komut kökten") söylesin.
    persistent_cwd: bool = False
    ask_user: bool = False  # belirsiz istekte kullanıcıya soru aracı (tools/ask_user.py)
    finish_check: bool = False  # "bitti"de eksik varsa bir kez hatırlatır (core/finish_check.py)
    # metne düz JSON yazılan araç çağrısını yakalar (core/tool_call_fallback.py)
    tool_call_fallback: bool = False
    # read_file sekmeli önek, edit_file sonucu bölgeyi gösterir. Bash'in yönlendirmesi ve talimat
    # eki tabana katlandı: bayrak bash aracını artık değiştirmez.
    tool_guidance: bool = False
    # Eski ad: bash zaman aşımı yönlendirmesi artık bash aracının kendisinde. Eski ayar
    # dosyaları kırılmasın diye kabul edilir; varsayılana girmez.
    timeout_hint: bool = False
    # talimata: kurulu ortamı yeniden kurma, görev dışı cila yapma (pilot madde 4). Ölçülmeden
    # varsayılana girmez: depo talimatıyla çatışabilir.
    scope_focus: bool = False
    # Talimatın sonuna ortam bölümü: çalışma dizini, OS, kabuk, git durumu, tarih, model
    # (core/environment.py). Alanın varsayılanı kapalı: eski kayıtlar o koşunun gerçeğini söylesin.
    environment: bool = False
    # skill'ler (tools/skill.py): talimata ad + açıklama listesi, gövde `skill` aracıyla.
    skills: bool = False
    # Eski dört cümlelik taban (prompts/minimal.md): yeni tabanın etkisini ölçen deney kolu.
    minimal_prompt: bool = False
    # Mesaj ajana gitmeden ayrı çağrıda netleşir; ajana İngilizce sürümü gider
    # (core/prompt_refine.py).
    prompt_refine: bool = False
    # Delegation tools (tools/subagent.py); not offered inside a sub-agent.
    subagents: bool = False
    # Alt ajan paylaşılan kökte değil kendi git worktree'sinde çalışır (environments/
    # worktrees.py); subagents gerektirir, onsuz etkisizdir. Git deposu yoksa/commit yoksa
    # sessizce paylaşılan köke düşer.
    subagent_worktrees: bool = False
    # Oversized tool output goes to `.openhood/tool-output/<call_id>.txt`; the model gets head and
    # tail plus the path (core/context.py). Replaces the middle cut of `output_limit`.
    output_spill: bool = False
    # PreToolUse/PostToolUse shell hooks from settings.json (core/hooks.py).
    hooks: bool = False
    # Summarizing compaction (core/compaction.py): over 85% of the model window, on a context
    # overflow, and on `/compact`, the conversation becomes a summary plus the latest user messages.
    compaction: bool = False
    # Role map (core/roles.py): compaction, prompt refinement and sub-agents may run on their own
    # model by tier and plan quota. Off: every call uses the main model.
    model_roles: bool = False
    # Guided architecture document (core/design_guide.py): the harness runs the skill's stages
    # (facts, story card, interview, skeleton, fill, check, report) and gates tools per stage.
    design_guide: bool = False

    @model_serializer(mode="wrap")
    def _drop_default_guide(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        """Records of runs without the layer stay as they were written before it existed."""
        data: dict[str, Any] = handler(self)
        if not self.design_guide:
            data.pop("design_guide", None)
        return data

    def tool_registry(
        self,
        root: Path,
        *,
        tracker: FileTracker | None = None,
        subagent_args: Mapping[str, Sequence[str]] | None = None,
        subagent_launch: Callable[[str, str], Launch] | None = None,
        subagent_started: Callable[[Any], None] | None = None,
        subagent_done: Callable[[SubagentResult, Any], None] | None = None,
        subagent_recall: Callable[[str], PartIdentity | None] | None = None,
    ) -> ToolRegistry:
        """Açık araçları, çalışma dizinine bağlı olarak kurar.

        tracker: the session's read-state tracker; a fresh one by default, never shared with
        another session or with directly built tools. subagent_args: extra CLI flags per harness
        name; subagent_launch: decided at each fresh launch (model roles; never for a resumed
        session); subagent_started / subagent_done: told when that child really started and, once,
        its result; subagent_recall: what an earlier run's sub-agent session started as."""
        environment = LocalEnvironment(root)
        tracker = tracker or FileTracker.for_session(root)
        tools = [_TOOL_FACTORIES[name](root, self, environment, tracker) for name in self.tools]
        if self.ask_user:
            tools.append(AskUser())
        if self.skills:
            tools.append(SkillTool(discover_skills(root), root))
        feed: PartFeed | None = None
        if self.subagents and agent_depth() < 1:
            extra = subagent_args or {}
            feed = PartFeed()
            tools += agent_tools(
                environment.subagents,
                root,
                lambda harness: list(extra.get(harness, ())),
                worktrees=self.subagent_worktrees,
                launch_args=subagent_launch,
                on_started=subagent_started,
                on_finished=subagent_done,
                feed=feed,
                # The crew is on when its roles really get their models.
                crew=self.model_roles and subagent_launch is not None,
                recall=subagent_recall,
            )
        return ToolRegistry(
            tools,
            shutdown=environment.shutdown,
            jobs=environment.jobs,
            parts=feed,
            subagents=environment.subagents if feed is not None else None,
        )


PRESETS: dict[str, Anatomy] = {
    # Seviye 0 çıplak modeldir: proje bağlamı da eklenmez (`raw+agents_md` ile açılır).
    "raw": Anatomy(name="raw", prompt="raw", save_code_blocks=True, agents_md=False),
    "files": Anatomy(name="files", tools=_FILE_TOOLS, environment=True),
    "bash": Anatomy(
        name="bash",
        tools=(*_FILE_TOOLS, *_BASH_TOOLS),
        persistent_cwd=True,
        ask_user=True,
        environment=True,
    ),
    "full": Anatomy(
        name="full",
        tools=(*_FILE_TOOLS, *_BASH_TOOLS, "fetch_url"),
        persistent_cwd=True,
        ask_user=True,
        environment=True,
    ),
}
# Product default: `bash` plus tool guidance, skills, context pruning, output spill, the
# tool-call fallback, compaction and the loop guard. Older defaults (LEGACY_DEFAULTS) are
# migrated to it when settings are read.
DEFAULT_PRESET = (
    "bash+tool_guidance+skills+context_prune+output_spill+tool_call_fallback+compaction+loop_guard"
)
# Names a settings file of revision R may hold as "the default" (not a deliberate choice). A
# file reads the sets of its own revision and every later one: a `bash` chosen on purpose after
# revision 1 is not reset by the move to revision 2. Add a new key when SETTINGS_REVISION grows.
LEGACY_DEFAULTS_BY_REVISION: dict[int, tuple[str, ...]] = {
    0: (
        "bash",
        "bash+tool_guidance",
        "bash+tool_guidance+skills",
        "bash+tool_guidance+skills+timeout_hint",
        "bash+tool_guidance+skills+timeout_hint+context_prune",
        "bash+tool_guidance+skills+timeout_hint+context_prune+output_spill",
    ),
    1: (
        "bash+tool_guidance+skills+context_prune+output_spill+tool_call_fallback",
        "bash+tool_guidance+skills+context_prune+output_spill+tool_call_fallback+compaction",
    ),
}
LEGACY_DEFAULTS = tuple(name for names in LEGACY_DEFAULTS_BY_REVISION.values() for name in names)

# Preset'in üstüne `+ad` ile açılıp `-ad` ile kapatılan katmanlar: `bash+loop_guard`.
# Varsayılanı açık olan katman (output_limit; bash/full'da persistent_cwd) `-ad` ile kapatılır.
LAYERS: dict[str, str] = {
    "loop_guard": "aynı araç çağrısı ya da aynı hata art arda 3 kez gelince modeli uyarır; "
    "sonucu da değişmiyorsa 5'te çağrıyı çalıştırmaz",
    "output_limit": "24.000 karakteri aşan araç çıktısının ortasını keser, modele ve kayda söyler",
    "agents_md": "projedeki AGENTS.md'yi (yoksa CLAUDE.md) talimata ekler; ctx hafıza bölümü hariç",
    "memory": "agent-context hafızası: görev başında not haritası, dosya okununca ilgili notlar",
    "test_guard": "düzenleme görevden önce var olan bir testten doğrulama silerse modele sorar",
    "narrow_scope": "talimata ekler: en dar yerde düzelt, mevcut testler ve belgeler sözleşmedir",
    "context_prune": "bağlam 60k token'ı aşınca son 5 adım dışındaki sonuçları nota çevirir",
    "persistent_cwd": "bash'te `cd` sonraki komutlara taşınır; kök dışına çıkmaz",
    "ask_user": "belirsiz istekte kullanıcıya soru sorma aracı; -p'de cevap yok, varsayım yazar",
    "finish_check": "bitirirken: düzenlemeden sonra komut yoksa ya da plan yarımsa bir kez sorar",
    "tool_call_fallback": "metne düz JSON yazılan araç çağrısını (bilinen ad + şemaya uyan "
    "argüman) yakalar; model boş elle 'bitti' sanılmaz",
    "tool_guidance": "araç arayüzü: sekmeli satır öneki, düzenleme sonucu bölge "
    "(bash yönlendirmesi ve bağımsız çağrılar artık tabanda)",
    "timeout_hint": "eski ad: zaman aşımı yönlendirmesi artık bash aracının kendisinde",
    "environment": "talimatın sonuna ortam: çalışma dizini, OS, kabuk, git durumu, tarih, model",
    "scope_focus": "talimata ekler: kurulu ortamı yeniden kurma, isteğin dışında cila yapma",
    "skills": "proje ve kullanıcı skill'lerinin ad + açıklama listesi talimata girer; gövdeyi "
    "model `skill` aracıyla yükler",
    "minimal_prompt": "taban talimat yerine eski dört cümlelik metin (deney kolu: yeni tabanın "
    "etkisini ölçer)",
    "subagents": "başka harness'lara (openhood, claude) alt ajan olarak iş verme: agent, "
    "agent_output, agent_stop; openhood alt ajanının iznini rolü belirler, claude'unki "
    "`subagent_args` ayarındadır; `live_id` ile "
    "kullanıcının açık sohbetine (onayıyla) mesaj gider",
    "subagent_worktrees": "alt ajan paylaşılan kökte değil projenin aynı commit'inden açılmış "
    "kendi git worktree'sinde çalışır; eşzamanlı alt ajanlar aynı dosyaya çakışmaz, ama alt "
    "ajanın dosya değişiklikleri süreç bitince worktree ile birlikte silinir — yalnız metin "
    "cevabı kalır; git deposu/commit yoksa sessizce paylaşılan köke düşer",
    "prompt_refine": "mesaj ayrı bir çağrıda netleşir; seçim sorulur, cevapsızda İngilizcesi "
    "ajana gider",
    "output_spill": "24.000 karakteri aşan araç çıktısının tamamı `.openhood/tool-output/` "
    "altına yazılır; modele baş, son ve dosya yolu gider (ortayı kesmenin yerine geçer)",
    "hooks": "settings.json'daki PreToolUse/PostToolUse kabuk kancaları; PreToolUse çıkış kodu 2 "
    "çağrıyı engeller",
    "model_roles": "bağlam özeti, istek netleştirme ve alt ajan kendi modelinde çalışabilir; "
    "kademe (güçlü/dengeli/ucuz) plan kotasına göre inip çıkar, kota dolunca ana modele döner; "
    "ana model görev ortasında değişmez",
    "design_guide": "mimari doküman isteğinde skill aşamalarını harness yürütür (olgular, hikâye "
    "kartı, en çok 7 soru, iskelet, doldurma, doğrulama, rapor); araçlar aşamaya göre kısılır, "
    "kaynaksız iddia etiketlenir ya da Açık soru olur",
    "compaction": "bağlam pencerenin %85'ini aşınca, pencereye sığmayınca ve `/compact` ile "
    "konuşmayı modele özetletir; geçmiş özet + son kullanıcı mesajları olur",
}


def compose(base: str, layers_on: set[str]) -> str:
    """Preset + açık katmanlar → ad: preset'in varsayılanından farklı olan katmanlar yazılır."""
    preset = PRESETS[base]
    changes = "".join(
        ("+" if layer in layers_on else "-") + layer
        for layer in LAYERS
        if (layer in layers_on) != getattr(preset, layer)
    )
    return base + changes


def get_preset(name: str) -> Anatomy:
    """Preset adı, ardından isteğe bağlı katman ekleri: `files`, `bash+loop_guard`."""
    base, *changes = re.split(r"(?=[+-])", name.strip())
    try:
        anatomy = PRESETS[base]
    except KeyError:
        known = ", ".join(PRESETS)
        raise ValueError(f"'{base}' adında katman paketi yok. Var olanlar: {known}") from None
    update: dict[str, object] = {}
    for change in changes:
        layer = change[1:]
        if layer not in LAYERS:
            known = ", ".join(LAYERS)
            raise ValueError(f"'{layer}' adında katman yok. Var olanlar: {known}")
        update[layer] = change[0] == "+"
    if not update:
        return anatomy
    return anatomy.model_copy(update={**update, "name": name.strip()})


# Layers a crew part never has: hooks run shell commands and the design guide writes files, both
# past the permission check; nobody is there to answer a question.
_NOT_FOR_PARTS = frozenset({"hooks", "design_guide", "subagents", "subagent_worktrees", "ask_user"})


def crew_anatomy(anatomy: Anatomy, policy: RolePolicy) -> Anatomy:
    """The layers of a crew part: the saved ones, narrowed to what its role may do. The tools
    come from the role, not from the saved pack: a `raw` or `full` user has the same crew."""
    if anatomy.prompt == "raw":
        anatomy = get_preset(DEFAULT_PRESET)
    writers = policy.writes if policy.role in WRITER_ROLES else frozenset[str]()
    layers = {layer for layer in LAYERS if getattr(anatomy, layer)} - _NOT_FOR_PARTS
    part = get_preset(compose("files", layers))
    tools = tuple(t for t in part.tools if t not in _WRITE_TOOLS or t in writers)
    return part.model_copy(update={"tools": tools, "save_code_blocks": False})


_WEB_TOOLS = ("fetch_url", "web_search")


def researcher_has_web(anatomy: Anatomy) -> bool:
    """Whether the researcher crew part really has a web tool and the network permission.

    Derived from the crew part anatomy built for the researcher role and its RolePolicy, never
    from the leader session's own tools or preset.
    """
    policy = RolePolicy("researcher")
    part = crew_anatomy(anatomy, policy)
    names = [name for name in _WEB_TOOLS if name in part.tools]
    if not names:
        return False
    registry = part.tool_registry(Path("."))
    try:
        return any(
            (tool := registry.get(name)) is not None and policy.may_use(tool)
            for name in names
        )
    finally:
        registry.shutdown()


def normalize_anatomy(name: str | None, revision: int = 0) -> str | None:
    """Saved anatomy name -> None when it is a former product default, else unchanged.

    Compares layers, not spelling, so `bash+skills+tool_guidance` counts as well. Only defaults
    of the file's `revision` and later count (see LEGACY_DEFAULTS_BY_REVISION). Unknown names
    are returned as they are (the caller reports them)."""
    if name is None:
        return None
    try:
        saved = get_preset(name).model_dump(exclude={"name"})
    except ValueError:
        return name
    for legacy in (
        n for r, names in LEGACY_DEFAULTS_BY_REVISION.items() if r >= revision for n in names
    ):
        if get_preset(legacy).model_dump(exclude={"name"}) == saved:
            return None
    return name


def is_product_default(anatomy: Anatomy) -> bool:
    """Same layers and tools as the product default, whatever the name spelling."""
    return anatomy.model_dump(exclude={"name"}) == get_preset(DEFAULT_PRESET).model_dump(
        exclude={"name"}
    )
