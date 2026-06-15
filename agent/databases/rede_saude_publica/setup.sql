DROP SCHEMA IF EXISTS saude_publica CASCADE;
CREATE SCHEMA saude_publica;
SET search_path TO saude_publica, public;

CREATE TABLE dim_estado (
    cod_uf INTEGER PRIMARY KEY,
    sigla_uf CHAR(2) NOT NULL UNIQUE,
    nome_estado TEXT NOT NULL,
    macro_regiao TEXT NOT NULL
);

CREATE TABLE dim_regiao_saude (
    regiao_saude_id INTEGER PRIMARY KEY,
    cod_uf INTEGER NOT NULL REFERENCES dim_estado(cod_uf),
    nome_regiao_saude TEXT NOT NULL,
    sede_municipal TEXT NOT NULL,
    modelo_gestao TEXT NOT NULL
);

CREATE TABLE dim_municipio (
    cod_municipio INTEGER PRIMARY KEY,
    cod_uf INTEGER NOT NULL REFERENCES dim_estado(cod_uf),
    regiao_saude_id INTEGER NOT NULL REFERENCES dim_regiao_saude(regiao_saude_id),
    nome_municipio TEXT NOT NULL,
    populacao_estimada INTEGER NOT NULL,
    porte_populacional TEXT NOT NULL,
    idhm NUMERIC(4, 3) NOT NULL
);

CREATE TABLE dim_tipo_unidade (
    tipo_unidade_id INTEGER PRIMARY KEY,
    nome_tipo_unidade TEXT NOT NULL,
    nivel_atencao TEXT NOT NULL,
    possui_leitos BOOLEAN NOT NULL
);

CREATE TABLE dim_unidade_saude (
    unidade_id INTEGER PRIMARY KEY,
    tipo_unidade_id INTEGER NOT NULL REFERENCES dim_tipo_unidade(tipo_unidade_id),
    cod_municipio INTEGER NOT NULL REFERENCES dim_municipio(cod_municipio),
    cnes TEXT NOT NULL UNIQUE,
    nome_unidade TEXT NOT NULL,
    esfera_administrativa TEXT NOT NULL,
    data_inauguracao DATE NOT NULL,
    ativa BOOLEAN NOT NULL,
    latitude NUMERIC(9, 6) NOT NULL,
    longitude NUMERIC(9, 6) NOT NULL
);

CREATE TABLE dim_especialidade (
    especialidade_id INTEGER PRIMARY KEY,
    nome_especialidade TEXT NOT NULL,
    area_clinica TEXT NOT NULL,
    exige_residencia BOOLEAN NOT NULL
);

CREATE TABLE dim_profissional (
    profissional_id INTEGER PRIMARY KEY,
    unidade_id INTEGER NOT NULL REFERENCES dim_unidade_saude(unidade_id),
    especialidade_id INTEGER NOT NULL REFERENCES dim_especialidade(especialidade_id),
    nome_profissional TEXT NOT NULL,
    conselho_sigla TEXT NOT NULL,
    uf_conselho CHAR(2) NOT NULL,
    carga_horaria_semanal INTEGER NOT NULL,
    vinculo TEXT NOT NULL,
    ativo BOOLEAN NOT NULL,
    data_admissao DATE NOT NULL
);

CREATE TABLE dim_paciente (
    paciente_id INTEGER PRIMARY KEY,
    sexo CHAR(1) NOT NULL,
    data_nascimento DATE NOT NULL,
    cod_municipio_residencia INTEGER NOT NULL REFERENCES dim_municipio(cod_municipio),
    faixa_renda TEXT NOT NULL,
    hipertenso BOOLEAN NOT NULL,
    diabetico BOOLEAN NOT NULL,
    asmatico BOOLEAN NOT NULL
);

CREATE TABLE dim_procedimento (
    procedimento_id INTEGER PRIMARY KEY,
    codigo_sigtap TEXT NOT NULL UNIQUE,
    nome_procedimento TEXT NOT NULL,
    complexidade TEXT NOT NULL,
    area_assistencial TEXT NOT NULL,
    custo_referencia NUMERIC(10, 2) NOT NULL,
    exige_internacao BOOLEAN NOT NULL
);

CREATE TABLE dim_medicamento (
    medicamento_id INTEGER PRIMARY KEY,
    nome_medicamento TEXT NOT NULL,
    classe_terapeutica TEXT NOT NULL,
    controlado BOOLEAN NOT NULL,
    temperatura_controlada BOOLEAN NOT NULL,
    unidade_medida TEXT NOT NULL
);

CREATE TABLE dim_fornecedor (
    fornecedor_id INTEGER PRIMARY KEY,
    nome_fornecedor TEXT NOT NULL,
    estado_sede CHAR(2) NOT NULL,
    natureza_juridica TEXT NOT NULL
);

CREATE TABLE dim_leito_tipo (
    leito_tipo_id INTEGER PRIMARY KEY,
    nome_leito_tipo TEXT NOT NULL,
    classificacao TEXT NOT NULL,
    uti BOOLEAN NOT NULL
);

CREATE TABLE dim_campanha_vacinacao (
    campanha_id INTEGER PRIMARY KEY,
    nome_campanha TEXT NOT NULL,
    imunizante TEXT NOT NULL,
    publico_alvo TEXT NOT NULL,
    data_inicio DATE NOT NULL,
    data_fim DATE NOT NULL
);

CREATE TABLE fato_atendimento (
    atendimento_id INTEGER PRIMARY KEY,
    paciente_id INTEGER NOT NULL REFERENCES dim_paciente(paciente_id),
    unidade_id INTEGER NOT NULL REFERENCES dim_unidade_saude(unidade_id),
    profissional_id INTEGER NOT NULL REFERENCES dim_profissional(profissional_id),
    data_atendimento TIMESTAMP NOT NULL,
    tipo_atendimento TEXT NOT NULL,
    canal_entrada TEXT NOT NULL,
    status_atendimento TEXT NOT NULL,
    tempo_espera_min INTEGER NOT NULL,
    custo_total NUMERIC(10, 2) NOT NULL,
    retorno_agendado BOOLEAN NOT NULL,
    classificacao_risco TEXT NOT NULL
);

CREATE TABLE fato_atendimento_procedimento (
    atendimento_procedimento_id INTEGER PRIMARY KEY,
    atendimento_id INTEGER NOT NULL REFERENCES fato_atendimento(atendimento_id),
    procedimento_id INTEGER NOT NULL REFERENCES dim_procedimento(procedimento_id),
    quantidade INTEGER NOT NULL,
    valor_unitario NUMERIC(10, 2) NOT NULL,
    desconto_governo_pct NUMERIC(5, 2) NOT NULL,
    resultado TEXT NOT NULL
);

CREATE TABLE fato_internacao (
    internacao_id INTEGER PRIMARY KEY,
    paciente_id INTEGER NOT NULL REFERENCES dim_paciente(paciente_id),
    unidade_id INTEGER NOT NULL REFERENCES dim_unidade_saude(unidade_id),
    leito_tipo_id INTEGER NOT NULL REFERENCES dim_leito_tipo(leito_tipo_id),
    data_admissao TIMESTAMP NOT NULL,
    data_alta TIMESTAMP NULL,
    diagnostico_principal TEXT NOT NULL,
    carater_internacao TEXT NOT NULL,
    desfecho TEXT NOT NULL,
    custo_total NUMERIC(12, 2) NOT NULL
);

CREATE TABLE fato_leito_dia (
    leito_dia_id BIGINT PRIMARY KEY,
    unidade_id INTEGER NOT NULL REFERENCES dim_unidade_saude(unidade_id),
    leito_tipo_id INTEGER NOT NULL REFERENCES dim_leito_tipo(leito_tipo_id),
    data_referencia DATE NOT NULL,
    leitos_operacionais INTEGER NOT NULL,
    leitos_ocupados INTEGER NOT NULL,
    leitos_bloqueados INTEGER NOT NULL
);

CREATE TABLE fato_estoque_medicamento (
    estoque_id BIGINT PRIMARY KEY,
    unidade_id INTEGER NOT NULL REFERENCES dim_unidade_saude(unidade_id),
    medicamento_id INTEGER NOT NULL REFERENCES dim_medicamento(medicamento_id),
    fornecedor_id INTEGER NOT NULL REFERENCES dim_fornecedor(fornecedor_id),
    data_posicao DATE NOT NULL,
    quantidade_disponivel INTEGER NOT NULL,
    estoque_minimo INTEGER NOT NULL,
    quantidade_vencida INTEGER NOT NULL,
    valor_unitario NUMERIC(10, 2) NOT NULL,
    lote TEXT NOT NULL
);

CREATE TABLE fato_vacinacao (
    vacinacao_id INTEGER PRIMARY KEY,
    paciente_id INTEGER NOT NULL REFERENCES dim_paciente(paciente_id),
    unidade_id INTEGER NOT NULL REFERENCES dim_unidade_saude(unidade_id),
    campanha_id INTEGER NOT NULL REFERENCES dim_campanha_vacinacao(campanha_id),
    data_aplicacao DATE NOT NULL,
    dose TEXT NOT NULL,
    fabricante TEXT NOT NULL,
    status_registro TEXT NOT NULL,
    grupo_prioritario TEXT NOT NULL,
    reacao_adversa BOOLEAN NOT NULL
);

INSERT INTO dim_estado (cod_uf, sigla_uf, nome_estado, macro_regiao) VALUES
    (26, 'PE', 'Pernambuco', 'Nordeste'),
    (29, 'BA', 'Bahia', 'Nordeste'),
    (31, 'MG', 'Minas Gerais', 'Sudeste'),
    (35, 'SP', 'Sao Paulo', 'Sudeste'),
    (41, 'PR', 'Parana', 'Sul');

INSERT INTO dim_regiao_saude (regiao_saude_id, cod_uf, nome_regiao_saude, sede_municipal, modelo_gestao) VALUES
    (1, 31, 'Centro Norte', 'Santa Luzia', 'Estadual'),
    (2, 31, 'Vale Verde', 'Sao Jose', 'Regionalizada'),
    (3, 29, 'Litoral Norte', 'Santa Maria', 'Regionalizada'),
    (4, 29, 'Sertao Vivo', 'Bom Jesus', 'Municipalizada'),
    (5, 26, 'Agreste Integrado', 'Nova Esperanca', 'Regionalizada'),
    (6, 26, 'Mata Sul', 'Santa Luzia', 'Estadual'),
    (7, 35, 'Rota dos Bandeirantes', 'Sao Jose', 'Estadual'),
    (8, 35, 'Vale do Sol', 'Santa Maria', 'Regionalizada'),
    (9, 41, 'Campos Gerais', 'Campo Verde', 'Regionalizada'),
    (10, 41, 'Vale do Iguacu', 'Rio Claro', 'Estadual');

INSERT INTO dim_municipio (cod_municipio, cod_uf, regiao_saude_id, nome_municipio, populacao_estimada, porte_populacional, idhm) VALUES
    (26001, 26, 5, 'Nova Esperanca', 170000, 'Grande', 0.701),
    (26002, 26, 6, 'Santa Luzia', 150000, 'Grande', 0.709),
    (26003, 26, 5, 'Boa Esperanca', 110000, 'Medio', 0.687),
    (26004, 26, 6, 'Serra Alta', 98000, 'Pequeno', 0.674),
    (29001, 29, 3, 'Santa Maria', 220000, 'Grande', 0.715),
    (29002, 29, 4, 'Bom Jesus', 120000, 'Medio', 0.681),
    (29003, 29, 3, 'Rio Claro', 105000, 'Medio', 0.693),
    (29004, 29, 4, 'Horizonte', 90000, 'Pequeno', 0.676),
    (31001, 31, 2, 'Bom Jesus', 190000, 'Grande', 0.756),
    (31002, 31, 1, 'Santa Luzia', 160000, 'Grande', 0.748),
    (31003, 31, 2, 'Sao Jose', 145000, 'Medio', 0.742),
    (31004, 31, 1, 'Vale Azul', 80000, 'Pequeno', 0.719),
    (35001, 35, 8, 'Santa Maria', 280000, 'Grande', 0.781),
    (35002, 35, 7, 'Sao Jose', 210000, 'Grande', 0.789),
    (35003, 35, 7, 'Nova Esperanca', 130000, 'Medio', 0.764),
    (35004, 35, 8, 'Campo Verde', 95000, 'Pequeno', 0.741),
    (41001, 41, 9, 'Campo Verde', 165000, 'Grande', 0.752),
    (41002, 41, 10, 'Rio Claro', 140000, 'Medio', 0.745),
    (41003, 41, 10, 'Sao Pedro', 100000, 'Medio', 0.738),
    (41004, 41, 9, 'Serra Alta', 85000, 'Pequeno', 0.726);

INSERT INTO dim_tipo_unidade (tipo_unidade_id, nome_tipo_unidade, nivel_atencao, possui_leitos) VALUES
    (1, 'UBS', 'Atencao Primaria', FALSE),
    (2, 'UPA 24h', 'Urgencia e Emergencia', FALSE),
    (3, 'Hospital Geral', 'Atencao Hospitalar', TRUE),
    (4, 'Hospital Materno Infantil', 'Atencao Hospitalar', TRUE),
    (5, 'Centro de Vacinacao', 'Vigilancia em Saude', FALSE);

WITH municipios AS (
    SELECT
        m.cod_municipio,
        m.nome_municipio,
        e.sigla_uf,
        ROW_NUMBER() OVER (ORDER BY m.cod_municipio) AS rn
    FROM dim_municipio m
    JOIN dim_estado e ON e.cod_uf = m.cod_uf
)
INSERT INTO dim_unidade_saude (
    unidade_id,
    tipo_unidade_id,
    cod_municipio,
    cnes,
    nome_unidade,
    esfera_administrativa,
    data_inauguracao,
    ativa,
    latitude,
    longitude
)
SELECT
    rn,
    1,
    cod_municipio,
    'CNES' || LPAD(rn::text, 7, '0'),
    'UBS Central ' || nome_municipio || ' ' || sigla_uf,
    'Municipal',
    DATE '2005-01-01' + (rn * 37)::INT,
    TRUE,
    ROUND((-24.800000 + rn * 0.220000)::numeric, 6),
    ROUND((-49.500000 + rn * 0.310000)::numeric, 6)
FROM municipios;

WITH municipios AS (
    SELECT
        m.cod_municipio,
        m.nome_municipio,
        m.populacao_estimada,
        e.sigla_uf,
        ROW_NUMBER() OVER (ORDER BY m.cod_municipio) AS rn
    FROM dim_municipio m
    JOIN dim_estado e ON e.cod_uf = m.cod_uf
)
INSERT INTO dim_unidade_saude (
    unidade_id,
    tipo_unidade_id,
    cod_municipio,
    cnes,
    nome_unidade,
    esfera_administrativa,
    data_inauguracao,
    ativa,
    latitude,
    longitude
)
SELECT
    rn + 20,
    CASE
        WHEN populacao_estimada >= 180000 THEN 3
        WHEN populacao_estimada >= 150000 THEN 4
        WHEN populacao_estimada >= 100000 THEN 2
        ELSE 5
    END AS tipo_unidade_id,
    cod_municipio,
    'CNES' || LPAD((rn + 20)::text, 7, '0'),
    CASE
        WHEN populacao_estimada >= 180000 THEN 'Hospital Regional ' || nome_municipio || ' ' || sigla_uf
        WHEN populacao_estimada >= 150000 THEN 'Hospital Materno Infantil ' || nome_municipio || ' ' || sigla_uf
        WHEN populacao_estimada >= 100000 THEN 'UPA 24h ' || nome_municipio || ' ' || sigla_uf
        ELSE 'Centro de Vacinacao ' || nome_municipio || ' ' || sigla_uf
    END,
    CASE
        WHEN populacao_estimada >= 150000 THEN 'Estadual'
        ELSE 'Municipal'
    END,
    DATE '2010-01-01' + (rn * 53)::INT,
    TRUE,
    ROUND((-24.600000 + rn * 0.220000)::numeric, 6),
    ROUND((-49.300000 + rn * 0.310000)::numeric, 6)
FROM municipios;

INSERT INTO dim_especialidade (especialidade_id, nome_especialidade, area_clinica, exige_residencia) VALUES
    (1, 'Clinica Medica', 'Clinica', TRUE),
    (2, 'Pediatria', 'Clinica', TRUE),
    (3, 'Ginecologia', 'Saude da Mulher', TRUE),
    (4, 'Cardiologia', 'Clinica', TRUE),
    (5, 'Ortopedia', 'Cirurgia', TRUE),
    (6, 'Infectologia', 'Clinica', TRUE),
    (7, 'Medicina de Familia', 'Atencao Primaria', TRUE),
    (8, 'Enfermagem', 'Multiprofissional', FALSE);

WITH unidades_base AS (
    SELECT
        u.unidade_id,
        u.tipo_unidade_id,
        e.sigla_uf,
        gs.slot,
        CASE
            WHEN u.tipo_unidade_id = 1 THEN (ARRAY[7, 8, 1, 2])[gs.slot]
            WHEN u.tipo_unidade_id = 2 THEN (ARRAY[1, 5, 8, 4])[gs.slot]
            WHEN u.tipo_unidade_id = 3 THEN (ARRAY[1, 4, 5, 6])[gs.slot]
            WHEN u.tipo_unidade_id = 4 THEN (ARRAY[3, 2, 8, 1])[gs.slot]
            ELSE (ARRAY[8, 6, 2, 7])[gs.slot]
        END AS especialidade_id
    FROM dim_unidade_saude u
    JOIN dim_municipio m ON m.cod_municipio = u.cod_municipio
    JOIN dim_estado e ON e.cod_uf = m.cod_uf
    CROSS JOIN generate_series(1, 4) AS gs(slot)
)
INSERT INTO dim_profissional (
    profissional_id,
    unidade_id,
    especialidade_id,
    nome_profissional,
    conselho_sigla,
    uf_conselho,
    carga_horaria_semanal,
    vinculo,
    ativo,
    data_admissao
)
SELECT
    ((unidade_id - 1) * 4) + slot AS profissional_id,
    unidade_id,
    especialidade_id,
    'Profissional ' || LPAD((((unidade_id - 1) * 4) + slot)::text, 4, '0'),
    CASE WHEN especialidade_id = 8 THEN 'COREN' ELSE 'CRM' END,
    sigla_uf,
    (ARRAY[40, 30, 20, 40])[slot],
    (ARRAY['estatutario', 'clt', 'residencia', 'terceirizado'])[slot],
    NOT (slot = 4 AND unidade_id % 7 = 0),
    DATE '2016-01-01' + (((unidade_id * 13) + slot * 17) % 2400)::INT
FROM unidades_base;

WITH municipios AS (
    SELECT ARRAY_AGG(cod_municipio ORDER BY cod_municipio) AS codigos
    FROM dim_municipio
)
INSERT INTO dim_paciente (
    paciente_id,
    sexo,
    data_nascimento,
    cod_municipio_residencia,
    faixa_renda,
    hipertenso,
    diabetico,
    asmatico
)
SELECT
    g,
    CASE WHEN g % 2 = 0 THEN 'F' ELSE 'M' END,
    DATE '1948-01-01' + ((g * 131) % 23000)::INT,
    (m.codigos[((g * 7 - 1) % 20) + 1])::INTEGER,
    CASE
        WHEN g % 5 = 0 THEN 'Baixa'
        WHEN g % 5 IN (1, 2) THEN 'Media'
        ELSE 'Alta'
    END,
    g % 5 = 0,
    g % 7 = 0,
    g % 11 = 0
FROM generate_series(1, 800) AS g
CROSS JOIN municipios m;

INSERT INTO dim_procedimento (procedimento_id, codigo_sigtap, nome_procedimento, complexidade, area_assistencial, custo_referencia, exige_internacao) VALUES
    (1, '0301010010', 'Consulta clinica', 'Baixa', 'Ambulatorial', 80.00, FALSE),
    (2, '0202010023', 'Hemograma completo', 'Baixa', 'Diagnostico', 25.00, FALSE),
    (3, '0204030090', 'Raio X simples', 'Media', 'Diagnostico', 120.00, FALSE),
    (4, '0205020041', 'Ultrassonografia', 'Media', 'Diagnostico', 180.00, FALSE),
    (5, '0211020036', 'Eletrocardiograma', 'Media', 'Cardiologia', 90.00, FALSE),
    (6, '0206010074', 'Tomografia', 'Alta', 'Diagnostico', 650.00, FALSE),
    (7, '0411010048', 'Parto cesareo', 'Alta', 'Obstetricia', 2500.00, TRUE),
    (8, '0408050167', 'Cirurgia ortopedica', 'Alta', 'Cirurgia', 3200.00, TRUE),
    (9, '0214010011', 'Aplicacao de vacina', 'Baixa', 'Imunizacao', 35.00, FALSE),
    (10, '0301100036', 'Curativo avancado', 'Media', 'Enfermagem', 140.00, FALSE),
    (11, '0301010088', 'Consulta pediatrica', 'Baixa', 'Ambulatorial', 90.00, FALSE),
    (12, '0416010025', 'Cateterismo', 'Alta', 'Cardiologia', 4200.00, TRUE);

INSERT INTO dim_medicamento (medicamento_id, nome_medicamento, classe_terapeutica, controlado, temperatura_controlada, unidade_medida) VALUES
    (1, 'Amoxicilina 500mg', 'Antibiotico', FALSE, FALSE, 'capsula'),
    (2, 'Losartana 50mg', 'Anti-hipertensivo', FALSE, FALSE, 'comprimido'),
    (3, 'Insulina Regular', 'Antidiabetico', FALSE, TRUE, 'frasco'),
    (4, 'Dipirona 1g', 'Analgésico', FALSE, FALSE, 'ampola'),
    (5, 'Ceftriaxona 1g', 'Antibiotico', FALSE, FALSE, 'frasco'),
    (6, 'Vacina Influenza', 'Imunobiologico', FALSE, TRUE, 'dose'),
    (7, 'Vacina COVID Atualizada', 'Imunobiologico', FALSE, TRUE, 'dose'),
    (8, 'Omeprazol 20mg', 'Gastroprotetor', FALSE, FALSE, 'capsula'),
    (9, 'Clopidogrel 75mg', 'Anticoagulante', TRUE, FALSE, 'comprimido'),
    (10, 'Salbutamol spray', 'Respiratorio', FALSE, FALSE, 'frasco');

INSERT INTO dim_fornecedor (fornecedor_id, nome_fornecedor, estado_sede, natureza_juridica) VALUES
    (1, 'BioDistribuidora Nacional', 'SP', 'Privada'),
    (2, 'Farmalog Nordeste', 'BA', 'Privada'),
    (3, 'Central Hospitalar Sul', 'PR', 'Privada'),
    (4, 'VidaFarma Publica', 'MG', 'Publica'),
    (5, 'LogMed Brasil', 'PE', 'Privada'),
    (6, 'Instituto ImunoSaude', 'SP', 'Publica');

INSERT INTO dim_leito_tipo (leito_tipo_id, nome_leito_tipo, classificacao, uti) VALUES
    (1, 'Leito Clinico', 'Clinico', FALSE),
    (2, 'Leito Cirurgico', 'Cirurgico', FALSE),
    (3, 'Leito Pediatrico', 'Pediatrico', FALSE),
    (4, 'UTI Adulto', 'UTI', TRUE);

INSERT INTO dim_campanha_vacinacao (campanha_id, nome_campanha, imunizante, publico_alvo, data_inicio, data_fim) VALUES
    (1, 'Campanha Influenza 2024', 'Influenza Trivalente', 'Idosos e grupos prioritarios', '2024-03-15', '2024-06-30'),
    (2, 'Multivacinacao Infantil 2024', 'Calendario Infantil', 'Criancas', '2024-08-01', '2024-09-30'),
    (3, 'Reforco COVID 2024', 'COVID Atualizada', 'Adultos e idosos', '2024-09-15', '2024-12-20'),
    (4, 'Campanha Influenza 2025', 'Influenza Trivalente', 'Idosos e grupos prioritarios', '2025-03-01', '2025-06-30');

WITH base AS (
    SELECT
        g,
        u.unidade_id,
        u.tipo_unidade_id,
        tu.nome_tipo_unidade
    FROM generate_series(1, 3200) AS g
    JOIN dim_unidade_saude u ON u.unidade_id = ((g - 1) % 40) + 1
    JOIN dim_tipo_unidade tu ON tu.tipo_unidade_id = u.tipo_unidade_id
)
INSERT INTO fato_atendimento (
    atendimento_id,
    paciente_id,
    unidade_id,
    profissional_id,
    data_atendimento,
    tipo_atendimento,
    canal_entrada,
    status_atendimento,
    tempo_espera_min,
    custo_total,
    retorno_agendado,
    classificacao_risco
)
SELECT
    g,
    ((g * 13 - 1) % 800) + 1,
    unidade_id,
    ((unidade_id - 1) * 4) + ((g - 1) % 4) + 1,
    TIMESTAMP '2024-01-01 07:00:00' + (((g * 3) % 455) || ' days')::INTERVAL + (((g * 7) % 11) || ' hours')::INTERVAL,
    CASE
        WHEN nome_tipo_unidade = 'Centro de Vacinacao' THEN 'vacinacao'
        WHEN nome_tipo_unidade = 'UPA 24h' THEN CASE WHEN g % 3 = 0 THEN 'urgencia' ELSE 'consulta' END
        WHEN nome_tipo_unidade LIKE 'Hospital%' THEN CASE WHEN g % 4 = 0 THEN 'urgencia' ELSE 'ambulatorial' END
        ELSE CASE WHEN g % 5 = 0 THEN 'retorno' ELSE 'consulta' END
    END,
    (ARRAY['espontaneo', 'regulacao', 'telefone', 'app_sus', 'encaminhamento', 'busca_ativa'])[((g - 1) % 6) + 1],
    CASE
        WHEN g % 19 = 0 THEN 'cancelado'
        WHEN g % 17 = 0 THEN 'faltou'
        ELSE 'realizado'
    END,
    CASE
        WHEN nome_tipo_unidade = 'UPA 24h' THEN 20 + (g % 90)
        WHEN nome_tipo_unidade LIKE 'Hospital%' THEN 15 + (g % 70)
        WHEN nome_tipo_unidade = 'Centro de Vacinacao' THEN 5 + (g % 25)
        ELSE 8 + (g % 50)
    END,
    ROUND((
        CASE
            WHEN nome_tipo_unidade = 'UBS' THEN 60
            WHEN nome_tipo_unidade = 'UPA 24h' THEN 110
            WHEN nome_tipo_unidade = 'Hospital Geral' THEN 180
            WHEN nome_tipo_unidade = 'Hospital Materno Infantil' THEN 210
            ELSE 45
        END + (g % 11) * 12
    )::NUMERIC, 2),
    g % 3 = 0,
    CASE
        WHEN g % 11 = 0 THEN 'vermelho'
        WHEN g % 7 = 0 THEN 'amarelo'
        WHEN g % 2 = 0 THEN 'verde'
        ELSE 'azul'
    END
FROM base;

WITH procedimentos_raw AS (
    SELECT
        fa.atendimento_id,
        1 AS ordem,
        CASE
            WHEN fa.tipo_atendimento = 'vacinacao' THEN 9
            WHEN dp.especialidade_id = 2 THEN 11
            WHEN dp.especialidade_id = 3 THEN 4
            WHEN dp.especialidade_id = 4 THEN 5
            WHEN dp.especialidade_id = 5 THEN 3
            WHEN dp.especialidade_id = 6 THEN 2
            WHEN dp.especialidade_id = 8 THEN 10
            ELSE 1
        END AS procedimento_id,
        1 AS quantidade,
        CASE
            WHEN fa.tipo_atendimento = 'urgencia' THEN 'estabilizado'
            ELSE 'concluido'
        END AS resultado
    FROM fato_atendimento fa
    JOIN dim_profissional dp ON dp.profissional_id = fa.profissional_id
    WHERE fa.status_atendimento = 'realizado'

    UNION ALL

    SELECT
        fa.atendimento_id,
        2 AS ordem,
        CASE
            WHEN fa.tipo_atendimento = 'urgencia' THEN 6
            WHEN fa.tipo_atendimento = 'ambulatorial' AND fa.atendimento_id % 5 = 0 THEN 4
            WHEN fa.tipo_atendimento = 'consulta' AND fa.atendimento_id % 7 = 0 THEN 2
            ELSE 3
        END AS procedimento_id,
        1 AS quantidade,
        'complementar' AS resultado
    FROM fato_atendimento fa
    WHERE fa.status_atendimento = 'realizado'
      AND fa.atendimento_id % 6 = 0
)
INSERT INTO fato_atendimento_procedimento (
    atendimento_procedimento_id,
    atendimento_id,
    procedimento_id,
    quantidade,
    valor_unitario,
    desconto_governo_pct,
    resultado
)
SELECT
    ROW_NUMBER() OVER (ORDER BY pr.atendimento_id, pr.ordem),
    pr.atendimento_id,
    pr.procedimento_id,
    pr.quantidade,
    ROUND((dp.custo_referencia * (1 + ((pr.atendimento_id + pr.ordem) % 5) * 0.03))::NUMERIC, 2),
    ROUND((CASE WHEN pr.ordem = 2 THEN ((pr.atendimento_id % 3) * 2.5) ELSE 0 END)::NUMERIC, 2),
    pr.resultado
FROM procedimentos_raw pr
JOIN dim_procedimento dp ON dp.procedimento_id = pr.procedimento_id;

WITH hospitais AS (
    SELECT
        u.unidade_id,
        ROW_NUMBER() OVER (ORDER BY u.unidade_id) AS rn
    FROM dim_unidade_saude u
    WHERE u.tipo_unidade_id IN (3, 4)
),
quantidade_hospitais AS (
    SELECT COUNT(*) AS total_hospitais FROM hospitais
),
base AS (
    SELECT
        g,
        h.unidade_id,
        TIMESTAMP '2024-01-05 09:00:00' + (((g * 2) % 430) || ' days')::INTERVAL + (((g * 5) % 12) || ' hours')::INTERVAL AS data_admissao,
        CASE
            WHEN g % 11 = 0 THEN 4
            WHEN g % 4 = 0 THEN 2
            WHEN g % 3 = 0 THEN 3
            ELSE 1
        END AS leito_tipo_id
    FROM generate_series(1, 480) AS g
    CROSS JOIN quantidade_hospitais q
    JOIN hospitais h ON h.rn = ((g - 1) % q.total_hospitais) + 1
)
INSERT INTO fato_internacao (
    internacao_id,
    paciente_id,
    unidade_id,
    leito_tipo_id,
    data_admissao,
    data_alta,
    diagnostico_principal,
    carater_internacao,
    desfecho,
    custo_total
)
SELECT
    g,
    ((g * 17 - 1) % 800) + 1,
    unidade_id,
    leito_tipo_id,
    data_admissao,
    CASE
        WHEN g % 14 = 0 THEN NULL
        ELSE data_admissao + (((g % 10) + 1) || ' days')::INTERVAL + (((g % 4) * 4) || ' hours')::INTERVAL
    END AS data_alta,
    (ARRAY['Pneumonia', 'Insuficiencia cardiaca', 'Fratura de membro', 'Crise asmática', 'Complicacao obstetrica', 'Infecção urinaria'])[((g - 1) % 6) + 1],
    CASE WHEN g % 5 = 0 THEN 'eletiva' ELSE 'urgencia' END,
    CASE
        WHEN g % 14 = 0 THEN 'em_andamento'
        WHEN g % 13 = 0 THEN 'transferido'
        WHEN g % 17 = 0 THEN 'obito'
        ELSE 'alta'
    END,
    ROUND((1200 + (g % 9) * 340 + leito_tipo_id * 220)::NUMERIC, 2)
FROM base;

WITH hospitais AS (
    SELECT unidade_id, tipo_unidade_id
    FROM dim_unidade_saude
    WHERE tipo_unidade_id IN (3, 4)
),
datas AS (
    SELECT GENERATE_SERIES(DATE '2024-01-01', DATE '2025-03-31', INTERVAL '1 day')::DATE AS data_referencia
),
base AS (
    SELECT
        h.unidade_id,
        h.tipo_unidade_id,
        lt.leito_tipo_id,
        lt.uti,
        d.data_referencia,
        CASE
            WHEN h.tipo_unidade_id = 3 AND lt.leito_tipo_id = 1 THEN 34 + (h.unidade_id % 6)
            WHEN h.tipo_unidade_id = 3 AND lt.leito_tipo_id = 2 THEN 18 + (h.unidade_id % 4)
            WHEN h.tipo_unidade_id = 3 AND lt.leito_tipo_id = 3 THEN 12 + (h.unidade_id % 3)
            WHEN h.tipo_unidade_id = 3 AND lt.leito_tipo_id = 4 THEN 8 + (h.unidade_id % 3)
            WHEN h.tipo_unidade_id = 4 AND lt.leito_tipo_id = 1 THEN 22 + (h.unidade_id % 5)
            WHEN h.tipo_unidade_id = 4 AND lt.leito_tipo_id = 2 THEN 10 + (h.unidade_id % 3)
            WHEN h.tipo_unidade_id = 4 AND lt.leito_tipo_id = 3 THEN 20 + (h.unidade_id % 4)
            ELSE 6 + (h.unidade_id % 2)
        END AS leitos_operacionais,
        CASE
            WHEN EXTRACT(DAY FROM d.data_referencia)::INT % 17 = 0 THEN 2
            WHEN EXTRACT(DAY FROM d.data_referencia)::INT % 11 = 0 THEN 1
            ELSE 0
        END AS leitos_bloqueados,
        CASE WHEN lt.uti THEN 0.76 ELSE 0.63 END
            + (EXTRACT(MONTH FROM d.data_referencia)::INT % 4) * 0.03
            + (h.unidade_id % 5) * 0.01 AS fator_ocupacao
    FROM hospitais h
    CROSS JOIN dim_leito_tipo lt
    CROSS JOIN datas d
)
INSERT INTO fato_leito_dia (
    leito_dia_id,
    unidade_id,
    leito_tipo_id,
    data_referencia,
    leitos_operacionais,
    leitos_ocupados,
    leitos_bloqueados
)
SELECT
    ROW_NUMBER() OVER (ORDER BY unidade_id, leito_tipo_id, data_referencia),
    unidade_id,
    leito_tipo_id,
    data_referencia,
    leitos_operacionais,
    LEAST(
        GREATEST(leitos_operacionais - leitos_bloqueados, 0),
        GREATEST(
            0,
            FLOOR((leitos_operacionais - leitos_bloqueados) * fator_ocupacao + ((EXTRACT(DAY FROM data_referencia)::INT % 5) - 2))::INT
        )
    ) AS leitos_ocupados,
    leitos_bloqueados
FROM base;

WITH posicoes AS (
    SELECT GENERATE_SERIES(DATE '2024-01-31', DATE '2025-03-31', INTERVAL '1 month')::DATE AS data_posicao
),
base AS (
    SELECT
        u.unidade_id,
        u.tipo_unidade_id,
        m.medicamento_id,
        m.controlado,
        p.data_posicao,
        ((EXTRACT(MONTH FROM p.data_posicao)::INT + u.unidade_id + m.medicamento_id - 1) % 6) + 1 AS fornecedor_id,
        18 + m.medicamento_id * 3 + (u.tipo_unidade_id * 2) AS estoque_minimo,
        GREATEST(
            0,
            18 + m.medicamento_id * 3 + (u.tipo_unidade_id * 2)
            + (((u.unidade_id * m.medicamento_id + EXTRACT(MONTH FROM p.data_posicao)::INT * 7) % 70) - 28)
        ) AS quantidade_disponivel,
        CASE
            WHEN EXTRACT(MONTH FROM p.data_posicao)::INT % 4 = 0 AND m.medicamento_id % 3 = 0 THEN ((u.unidade_id + m.medicamento_id) % 6)
            WHEN EXTRACT(MONTH FROM p.data_posicao)::INT % 6 = 0 AND m.controlado THEN ((u.unidade_id + 2) % 4)
            ELSE 0
        END AS quantidade_vencida,
        CASE m.medicamento_id
            WHEN 1 THEN 0.85
            WHEN 2 THEN 0.42
            WHEN 3 THEN 34.50
            WHEN 4 THEN 2.10
            WHEN 5 THEN 7.80
            WHEN 6 THEN 18.00
            WHEN 7 THEN 42.00
            WHEN 8 THEN 0.33
            WHEN 9 THEN 1.90
            ELSE 12.40
        END AS valor_unitario
    FROM dim_unidade_saude u
    CROSS JOIN dim_medicamento m
    CROSS JOIN posicoes p
)
INSERT INTO fato_estoque_medicamento (
    estoque_id,
    unidade_id,
    medicamento_id,
    fornecedor_id,
    data_posicao,
    quantidade_disponivel,
    estoque_minimo,
    quantidade_vencida,
    valor_unitario,
    lote
)
SELECT
    ROW_NUMBER() OVER (ORDER BY unidade_id, medicamento_id, data_posicao),
    unidade_id,
    medicamento_id,
    fornecedor_id,
    data_posicao,
    quantidade_disponivel,
    estoque_minimo,
    quantidade_vencida,
    ROUND(valor_unitario::NUMERIC, 2),
    'L' || TO_CHAR(data_posicao, 'YYYYMM') || '-' || LPAD(unidade_id::TEXT, 2, '0') || '-' || LPAD(medicamento_id::TEXT, 2, '0')
FROM base;

WITH unidades_vacina AS (
    SELECT ARRAY_AGG(unidade_id ORDER BY unidade_id) AS ids
    FROM dim_unidade_saude
    WHERE tipo_unidade_id IN (1, 5)
)
INSERT INTO fato_vacinacao (
    vacinacao_id,
    paciente_id,
    unidade_id,
    campanha_id,
    data_aplicacao,
    dose,
    fabricante,
    status_registro,
    grupo_prioritario,
    reacao_adversa
)
SELECT * FROM (
    SELECT
        seq AS vacinacao_id,
        ((seq * 11 - 1) % 800) + 1 AS paciente_id,
        (uv.ids[((seq - 1) % ARRAY_LENGTH(uv.ids, 1)) + 1])::INT AS unidade_id,
        1 AS campanha_id,
        DATE '2024-03-15' + ((seq * 3) % 107)::INT AS data_aplicacao,
        'dose unica' AS dose,
        CASE WHEN seq % 2 = 0 THEN 'Butantan' ELSE 'Fiocruz' END AS fabricante,
        CASE WHEN seq % 17 = 0 THEN 'digitada_tardia' ELSE 'aplicada' END AS status_registro,
        CASE
            WHEN seq % 5 = 0 THEN 'idosos'
            WHEN seq % 7 = 0 THEN 'gestantes'
            ELSE 'grupos_prioritarios'
        END AS grupo_prioritario,
        seq % 41 = 0 AS reacao_adversa
    FROM generate_series(1, 500) AS seq
    CROSS JOIN unidades_vacina uv

    UNION ALL

    SELECT
        500 + seq AS vacinacao_id,
        ((seq * 13 - 1) % 800) + 1 AS paciente_id,
        (uv.ids[((seq + 3 - 1) % ARRAY_LENGTH(uv.ids, 1)) + 1])::INT AS unidade_id,
        2 AS campanha_id,
        DATE '2024-08-01' + ((seq * 2) % 60)::INT AS data_aplicacao,
        CASE WHEN seq % 2 = 0 THEN 'D1' ELSE 'D2' END AS dose,
        'Ministerio da Saude' AS fabricante,
        CASE WHEN seq % 19 = 0 THEN 'digitada_tardia' ELSE 'aplicada' END AS status_registro,
        CASE
            WHEN seq % 3 = 0 THEN 'criancas'
            WHEN seq % 5 = 0 THEN 'escolares'
            ELSE 'puericultura'
        END AS grupo_prioritario,
        seq % 67 = 0 AS reacao_adversa
    FROM generate_series(1, 420) AS seq
    CROSS JOIN unidades_vacina uv

    UNION ALL

    SELECT
        920 + seq AS vacinacao_id,
        ((seq * 17 - 1) % 800) + 1 AS paciente_id,
        (uv.ids[((seq + 7 - 1) % ARRAY_LENGTH(uv.ids, 1)) + 1])::INT AS unidade_id,
        3 AS campanha_id,
        DATE '2024-09-15' + ((seq * 4) % 97)::INT AS data_aplicacao,
        'reforco' AS dose,
        CASE WHEN seq % 2 = 0 THEN 'Pfizer' ELSE 'Moderna' END AS fabricante,
        CASE WHEN seq % 23 = 0 THEN 'digitada_tardia' ELSE 'aplicada' END AS status_registro,
        CASE
            WHEN seq % 4 = 0 THEN 'idosos'
            WHEN seq % 6 = 0 THEN 'cronicos'
            ELSE 'adultos'
        END AS grupo_prioritario,
        seq % 59 = 0 AS reacao_adversa
    FROM generate_series(1, 480) AS seq
    CROSS JOIN unidades_vacina uv

    UNION ALL

    SELECT
        1400 + seq AS vacinacao_id,
        ((seq * 19 - 1) % 800) + 1 AS paciente_id,
        (uv.ids[((seq + 11 - 1) % ARRAY_LENGTH(uv.ids, 1)) + 1])::INT AS unidade_id,
        4 AS campanha_id,
        DATE '2025-03-01' + ((seq * 3) % 31)::INT AS data_aplicacao,
        'dose unica' AS dose,
        CASE WHEN seq % 2 = 0 THEN 'Butantan' ELSE 'Fiocruz' END AS fabricante,
        CASE WHEN seq % 13 = 0 THEN 'digitada_tardia' ELSE 'aplicada' END AS status_registro,
        CASE
            WHEN seq % 4 = 0 THEN 'idosos'
            WHEN seq % 7 = 0 THEN 'cronicos'
            ELSE 'grupos_prioritarios'
        END AS grupo_prioritario,
        seq % 53 = 0 AS reacao_adversa
    FROM generate_series(1, 400) AS seq
    CROSS JOIN unidades_vacina uv
) v;

CREATE INDEX idx_unidade_municipio ON dim_unidade_saude (cod_municipio);
CREATE INDEX idx_profissional_unidade ON dim_profissional (unidade_id);
CREATE INDEX idx_paciente_municipio ON dim_paciente (cod_municipio_residencia);
CREATE INDEX idx_atendimento_data ON fato_atendimento (data_atendimento);
CREATE INDEX idx_atendimento_status ON fato_atendimento (status_atendimento);
CREATE INDEX idx_atendimento_unidade ON fato_atendimento (unidade_id);
CREATE INDEX idx_atendimento_paciente ON fato_atendimento (paciente_id);
CREATE INDEX idx_atendimento_proc_atendimento ON fato_atendimento_procedimento (atendimento_id);
CREATE INDEX idx_internacao_data ON fato_internacao (data_admissao, data_alta);
CREATE INDEX idx_internacao_unidade ON fato_internacao (unidade_id);
CREATE INDEX idx_leito_dia_data ON fato_leito_dia (data_referencia);
CREATE INDEX idx_leito_dia_unidade_tipo ON fato_leito_dia (unidade_id, leito_tipo_id);
CREATE INDEX idx_estoque_data ON fato_estoque_medicamento (data_posicao);
CREATE INDEX idx_estoque_unidade_medicamento ON fato_estoque_medicamento (unidade_id, medicamento_id);
CREATE INDEX idx_vacinacao_data ON fato_vacinacao (data_aplicacao);
CREATE INDEX idx_vacinacao_campanha ON fato_vacinacao (campanha_id);

ANALYZE;
