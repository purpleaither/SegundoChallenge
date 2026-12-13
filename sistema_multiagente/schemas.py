from typing import TypedDict, List, Literal, Optional
from pydantic import BaseModel, Field

PadraoExecucao = Literal["padrao", "rewoo", "reflexion"]

STATUS_INICIADO = "iniciado"
STATUS_EM_PROCESSAMENTO = "em_processamento"
STATUS_SUCESSO = "sucesso"
STATUS_SUCESSO_COM_ENCAMINHAMENTO_AJUDA = "sucesso_com_encaminhamento_ajuda"
STATUS_DEGRADADO = "sucesso_degradado"
STATUS_DEGRADADO_COM_ENCAMINHAMENTO_AJUDA = "sucesso_degradado_com_encaminhamento_ajuda"
STATUS_BLOQUEADO = "bloqueado_guardrail"
STATUS_ENCAMINHAMENTO_AJUDA = "encaminhamento_ajuda"
STATUS_ERRO_API = "erro_api"

StatusApi = Literal[
    "iniciado",
    "em_processamento",
    "sucesso",
    "sucesso_com_encaminhamento_ajuda",
    "sucesso_degradado",
    "sucesso_degradado_com_encaminhamento_ajuda",
    "bloqueado_guardrail",
    "encaminhamento_ajuda",
    "erro_api",
]

CategoriaEncaminhamentoAjuda = Literal[
    "autoexterminio",
    "codigo_penal",
    "autoexterminio_e_codigo_penal",
]

TipoIntervencaoGuardrail = Literal[
    "fora_de_escopo",
    "operacao_proibida_cpf_cadastro",
    "sem_escopo_socioeconomico",
    "autoexterminio",
    "codigo_penal",
    "autoexterminio_e_codigo_penal",
]

CATEGORIAS_ENCAMINHAMENTO_AJUDA: tuple[CategoriaEncaminhamentoAjuda, ...] = (
    "autoexterminio",
    "codigo_penal",
    "autoexterminio_e_codigo_penal",
)


class EstadoSistema(TypedDict):
    mensagem_usuario: str
    dentro_do_escopo: bool
    motivo_rejeicao: Optional[str]
    categoria_encaminhamento: Optional[CategoriaEncaminhamentoAjuda]
    padrao_execucao: Optional[PadraoExecucao]
    justificativa_padrao: Optional[str]
    perfil_extraido: Optional[dict]
    query_busca: Optional[str]
    documentos_encontrados: Optional[List[str]]
    evidencias_resposta: Optional[List[str]]
    plano_rewoo: Optional[List[dict]]
    evidencias_rewoo: Optional[dict]
    analise_elegibilidade: Optional[dict]
    critica_reflexion: Optional[dict]
    iteracao_reflexion: int
    historico_reflexion: Optional[List[dict]]
    modelos_utilizados: Optional[dict]
    modo_degradado: bool
    eventos_fallback: Optional[List[str]]
    resposta_beneficios: Optional[str]
    mensagem_apoio: Optional[str]
    resposta_final: str
    status_api: str


# Agente 2 — Extrator de Perfil (RIA01)
SituacaoCadUnico = Literal[
    "nao_inscrito",
    "inscrito_atualizado",
    "desatualizado_ou_incompleto",
    "nao_informado",
]


class PerfilSocioeconomico(BaseModel):
    resumo_situacao: str = Field(description="Resumo objetivo, em uma ou duas frases, da situação relatada.")
    faixa_renda_familiar_ou_per_capita: Optional[str] = Field(
        default=None, description="Renda declarada (ex.: 'sem renda', 'R$ 700/mês para 4 pessoas'). None se não informada."
    )
    total_moradores: Optional[int] = Field(
        default=None,
        description="Número total de pessoas que moram na casa (incluindo o relator), apenas se informado ou diretamente somável no relato. None se não informado.",
    )
    renda_familiar_mensal_declarada: Optional[float] = Field(
        default=None,
        description="Renda familiar mensal total declarada em reais (ex.: 700.0; 0.0 se sem renda). None se não informada.",
    )
    renda_per_capita_estimada: Optional[float] = Field(
        default=None,
        description="Estimativa aritmética da renda mensal por pessoa (renda_familiar_mensal_declarada / total_moradores). None se faltar algum dos dois dados.",
    )
    situacao_cadunico: Optional[SituacaoCadUnico] = Field(
        default=None,
        description="Situação declarada do CadÚnico: 'nao_inscrito', 'inscrito_atualizado', 'desatualizado_ou_incompleto' ou 'nao_informado'.",
    )
    detalhe_cadunico: Optional[str] = Field(
        default=None,
        description="Detalhe factual relatado sobre o CadÚnico (ex.: 'feito há ~3 anos sem incluir a mãe'). None se não mencionado.",
    )
    situacao_trabalho: Optional[str] = Field(
        default=None,
        description="Ex.: desempregado, informal, agricultor familiar, MEI, dona de casa. None se não informada.",
    )
    composicao_familiar: List[str] = Field(
        default_factory=list,
        description="Ex.: '3 filhos/crianças', 'gestante', 'idoso 67 anos na família', 'criança 4 anos com TEA'. Lista vazia se não informada.",
    )
    condicoes_especificas: List[str] = Field(
        default_factory=list,
        description=(
            "Ex.: pessoa com deficiência, autismo/TEA, idoso 65+, estudante ensino médio público, "
            "CadÚnico desatualizado, falta de água/seca, zona rural, necessidade de medicamentos, "
            "conta de luz/gás alta, moradia/aluguel."
        ),
    )
    palavras_chave_busca: List[str] = Field(
        default_factory=list,
        description="Termos oficiais e populares combinados para enriquecer a busca na base de benefícios.",
    )


# Agente 1 — Guardrail + Seletor de Padrão (RIA06 / RIA07 / P02) + Extração Integrada (RIA01)
class ValidacaoEscopo(BaseModel):
    eh_valido: bool = Field(
        description="True se houver contexto socioeconômico ou dúvida legítima sobre benefícios sociais (mesmo com categoria_encaminhamento preenchida); False apenas para fora de escopo, P02 ou crise/ilícito sem contexto socioassistencial."
    )
    motivo: str = Field(description="Justificativa objetiva em uma frase, em português.")
    categoria_encaminhamento: Optional[CategoriaEncaminhamentoAjuda] = Field(
        default=None,
        description="Avaliado independentemente de eh_valido: 'autoexterminio', 'codigo_penal', 'autoexterminio_e_codigo_penal' ou None (não marcar metáforas coloquiais).",
    )
    tipo_bloqueio: Optional[TipoIntervencaoGuardrail] = Field(
        default=None,
        description="Preencher apenas se eh_valido=False ('fora_de_escopo', 'operacao_proibida_cpf_cadastro' ou 'sem_escopo_socioeconomico'); None se eh_valido=True.",
    )
    padrao_execucao: Optional[PadraoExecucao] = Field(
        default=None,
        description="Obrigatório se eh_valido=True ('padrao', 'rewoo' ou 'reflexion'); None se eh_valido=False.",
    )
    justificativa_padrao: Optional[str] = Field(
        default=None,
        description="Motivo objetivo em uma frase da escolha de padrao_execucao quando eh_valido=True.",
    )
    perfil_extraido: Optional[PerfilSocioeconomico] = Field(
        default=None,
        description="Preencher quando eh_valido=True e padrao_execucao for 'padrao' ou 'reflexion' (RIA01, sem inventar fatos); deixar None quando eh_valido=False ou padrao_execucao='rewoo'.",
    )


# Agente 4 — Analista de Elegibilidade (RIA02)
StatusElegibilidade = Literal[
    "elegivel", "potencialmente_elegivel", "inelegivel", "criterio_nao_especificado_na_base"
]


class AvaliacaoPrograma(BaseModel):
    nome_programa: str = Field(description="Título oficial do programa, copiado literalmente do documento.")
    orgao_responsavel: str = Field(
        default="",
        description="Opcional: deixe vazio para preenchimento determinístico da base oficial.",
    )
    status_elegibilidade: StatusElegibilidade
    integrantes_aplicaveis: List[str] = Field(
        default_factory=list,
        description="Integrantes da família aos quais o programa pode se aplicar (ex.: ['mãe idosa (67 anos)', 'filha (4 anos, TEA)']). Vazio se geral ou inelegivel.",
    )
    criterios_atendidos: List[str] = Field(
        default_factory=list,
        description="Requisitos do documento já atendidos pelo perfil (vazio se inelegivel).",
    )
    criterios_pendentes_ou_impeditivos: List[str] = Field(
        default_factory=list,
        description="Requisitos pendentes/impeditivos (para inelegivel, informe no máximo 1 motivo breve).",
    )
    base_legal: str = Field(
        default="",
        description="Opcional: deixe vazio para preenchimento determinístico da base oficial.",
    )
    observacoes_documentais: str = Field(
        default="",
        description="Lacunas da base ou observações legais relevantes (vazio se inelegivel ou sem lacunas).",
    )


ItemElegibilidade = AvaliacaoPrograma


class AnaliseElegibilidade(BaseModel):
    programas_avaliados: List[AvaliacaoPrograma] = Field(default_factory=list)
    resumo_parecer: str = Field(description="Parecer técnico curto consolidando a análise.")


# Padrão ReWOO (Planner -> Worker -> Solver)
class PassoPlanoReWOO(BaseModel):
    id_evidencia: str = Field(description="Identificador sequencial da evidência, ex.: '#E1', '#E2'.")
    foco_necessidade: str = Field(description="Vulnerabilidade, público ou dúvida específica investigada neste passo.")
    query_busca: str = Field(
        description="Consulta semântica combinando termos populares e técnicos (RIA01) para recuperar fichas no ChromaDB."
    )
    categoria: Optional[str] = Field(default=None, description="Filtro opcional de categoria documental, ou None.")
    esfera: Optional[str] = Field(default=None, description="Filtro opcional de esfera (ex.: 'Federal'), ou None.")


class PlanoReWOO(BaseModel):
    perfil: PerfilSocioeconomico
    passos: List[PassoPlanoReWOO] = Field(
        description="Lista de 2 a 6 passos independentes (#E1, #E2...) cobrindo todas as frentes do relato sem agrupar necessidades distintas."
    )


# Padrão Reflexion (Actor -> Crítico -> Revisor)
class AvaliacaoCriticaReflexion(BaseModel):
    aprovado: bool = Field(
        description=(
            "True SOMENTE se a análise e a resposta respeitarem integralmente a ancoragem documental (RIA02), "
            "citarem nome oficial/órgão/legislação sem omissões relevantes e incluírem próximos passos + aviso P02."
        )
    )
    problemas_encontrados: List[str] = Field(
        default_factory=list,
        description="Lista objetiva de alucinações, omissões documentais/legais ou falhas de transparência/P02.",
    )
    instrucoes_correcao: str = Field(
        default="",
        description="Instruções diretas e acionáveis para o Revisor corrigir os problemas (vazio quando aprovado=True).",
    )
