# Tabelas Disponíveis

## Tabelas Dimensão
- **dim_estado**: Estados com código UF, sigla, nome e macro-região.
- **dim_regiao_saude**: Regiões de saúde vinculadas ao estado, com sede municipal e modelo de gestão.
- **dim_municipio**: Municípios com população estimada, porte populacional, IDHM sintético e vínculo regional.
- **dim_tipo_unidade**: Classificação da unidade de saúde, nível de atenção e indicação de leitos.
- **dim_unidade_saude**: Cadastro das unidades com CNES, município, tipo, esfera administrativa, data de inauguração e status.
- **dim_especialidade**: Especialidades clínicas com área assistencial e exigência de residência.
- **dim_profissional**: Profissionais vinculados a uma unidade e especialidade, com conselho, vínculo e carga horária.
- **dim_paciente**: Pacientes sintéticos com município de residência, faixa de renda e marcadores clínicos.
- **dim_procedimento**: Catálogo de procedimentos com código SIGTAP, complexidade e custo de referência.
- **dim_medicamento**: Catálogo de medicamentos e imunizantes com classe terapêutica e requisitos logísticos.
- **dim_fornecedor**: Fornecedores do estoque, com UF de sede e natureza jurídica.
- **dim_leito_tipo**: Tipos de leito hospitalar, classificação assistencial e indicador de UTI.
- **dim_campanha_vacinacao**: Campanhas de vacinação com imunizante, público-alvo e período.

## Tabelas Fato e Bridge
- **fato_atendimento**: Produção ambulatorial, de urgência e vacinação, com tempo de espera, canal de entrada e custo.
- **fato_atendimento_procedimento**: Bridge de procedimentos realizados em cada atendimento, com quantidade, valor e resultado.
- **fato_internacao**: Internações hospitalares com datas, diagnóstico, desfecho e custo.
- **fato_leito_dia**: Fotografia diária de leitos operacionais, ocupados e bloqueados por unidade e tipo.
- **fato_estoque_medicamento**: Posição temporal de estoque por unidade, medicamento e fornecedor.
- **fato_vacinacao**: Aplicações de doses por paciente, unidade e campanha de vacinação.
