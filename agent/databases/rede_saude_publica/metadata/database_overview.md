# Banco de Dados: saude_publica

## Propósito
Este banco de dados sintético representa uma rede de saúde pública brasileira com dimensões territoriais, oferta assistencial, pacientes, internações, estoque de medicamentos e campanhas de vacinação. Ele é usado para testar generalização Text-to-SQL em um domínio governamental de saúde.

## Estrutura Geral
- **Tabelas Dimensão**: Dados de referência para geografia (`dim_estado`, `dim_regiao_saude`, `dim_municipio`), rede assistencial (`dim_tipo_unidade`, `dim_unidade_saude`, `dim_leito_tipo`), pessoas (`dim_profissional`, `dim_paciente`), catálogos clínicos (`dim_especialidade`, `dim_procedimento`) e insumos/campanhas (`dim_medicamento`, `dim_fornecedor`, `dim_campanha_vacinacao`).
- **Tabelas Fato e Bridge**: Produção assistencial (`fato_atendimento`, `fato_atendimento_procedimento`), internações e capacidade hospitalar (`fato_internacao`, `fato_leito_dia`), logística farmacêutica (`fato_estoque_medicamento`) e vacinação (`fato_vacinacao`).
- **Schema**: Os dados estão armazenados no schema `saude_publica`.

## Conceitos de Negócio Principais
- **Atendimento realizado**: Registro em `fato_atendimento` com `status_atendimento = 'realizado'`.
- **Tempo de espera**: Medido em minutos na coluna `tempo_espera_min`.
- **Tempo de permanência**: Em `fato_internacao`, deve ser calculado como `data_alta - data_admissao`. Internações com `data_alta IS NULL` estão em andamento e devem ser excluídas de médias, medianas e durações encerradas.
- **Taxa de ocupação de leito**: Deve usar `leitos_ocupados / NULLIF(leitos_operacionais - leitos_bloqueados, 0)` quando a pergunta pedir ocupação real.
- **Estoque crítico**: Ocorre quando `quantidade_disponivel < estoque_minimo` em `fato_estoque_medicamento`.
- **Posição mais recente de estoque**: Deve ser obtida pela maior `data_posicao` disponível.
- **Profissional ativo**: Em `dim_profissional`, corresponde a `ativo = true`.
- **Unidade ativa**: Em `dim_unidade_saude`, corresponde a `ativa = true`.
- **Campanhas de influenza**: Estão em `dim_campanha_vacinacao` e não representam toda a vacinação do banco. Quando a pergunta pedir influenza, filtre a campanha correta.
- **Custos assistenciais**: O banco separa custo de atendimento (`fato_atendimento.custo_total`), custo de internação (`fato_internacao.custo_total`) e valor de procedimento (`fato_atendimento_procedimento.valor_unitario * quantidade`).

## Notas Importantes
- **Dados Sintéticos**: A base é artificial e foi construída para avaliação de Text-to-SQL, não para retratar produção real do SUS.
- **Temporalidade**: Há fatos entre 2024 e 2025. `fato_leito_dia` cobre datas diárias de 2024-01-01 a 2025-03-31; `fato_estoque_medicamento` traz posições mensais de 2024-01-31 a 2025-03-31; campanhas e vacinações também se concentram em 2024 e 2025.
- **Municípios Homônimos**: Há nomes repetidos em estados diferentes (por exemplo, `Santa Luzia`, `Bom Jesus` e `Nova Esperanca`). Para evitar ambiguidade, combine município com `cod_uf` ou `sigla_uf`.
- **Coordenadas**: `dim_unidade_saude` armazena latitude e longitude em graus decimais, sem coluna `geometry`.
- **Valores Monetários**: Custos e valores unitários estão em reais sintéticos.
- **Capitalização dos Valores**: Diversos domínios textuais usam valores exatos sem acentos ou em minúsculas, como `realizado`, `digitada_tardia`, `Media` e `Atencao Hospitalar`. Preserve a grafia armazenada ao filtrar.

## Joins Comuns
- **Hierarquia Geográfica**: `dim_regiao_saude.cod_uf` → `dim_estado.cod_uf`; `dim_municipio.cod_uf` → `dim_estado.cod_uf`; `dim_municipio.regiao_saude_id` → `dim_regiao_saude.regiao_saude_id`.
- **Rede Assistencial**: `dim_unidade_saude.cod_municipio` → `dim_municipio.cod_municipio`; `dim_unidade_saude.tipo_unidade_id` → `dim_tipo_unidade.tipo_unidade_id`.
- **Profissionais**: `dim_profissional.unidade_id` → `dim_unidade_saude.unidade_id`; `dim_profissional.especialidade_id` → `dim_especialidade.especialidade_id`.
- **Pacientes**: `dim_paciente.cod_municipio_residencia` → `dim_municipio.cod_municipio`.
- **Atendimentos**: `fato_atendimento` conecta paciente, unidade e profissional; `fato_atendimento_procedimento.atendimento_id` → `fato_atendimento.atendimento_id`.
- **Internações e Leitos**: `fato_internacao.leito_tipo_id` → `dim_leito_tipo.leito_tipo_id`; `fato_leito_dia` conecta unidade hospitalar, tipo de leito e data de referência.
- **Estoque**: `fato_estoque_medicamento` conecta unidade, medicamento e fornecedor por data.
- **Vacinação**: `fato_vacinacao` conecta paciente, unidade e campanha de vacinação.
