# Changelog

Formato [Keep a Changelog](https://keepachangelog.com/pt-BR/1.1.0/); versões
[SemVer](https://semver.org/lang/pt-BR/). Commits seguem
[Conventional Commits](https://www.conventionalcommits.org/pt-br/v1.0.0/).

## [Não lançado]

## [1.3.1] — 2026-12-24

### Corrigido

- **Programa fechado no meio da análise não perde as decisões:** ao abrir de novo, a
  análise da caixa recomeça sozinha, no mesmo lote e com o mesmo perfil, e tudo o que já
  foi decidido continua. Se a pasta sumiu ou falta arquivo, a caixa mostra o motivo e solta
  a trava. A trava assumida por outra máquina continua com ela
  ([ADR-0036](docs/adr/0036-retomada-e-falha-isolada-por-pagina.md)).
- **Trava solta não volta sozinha:** se a caixa era concluída no instante em que a trava
  estava sendo renovada, a trava reaparecia sem dono por dez minutos.
- **"Corrigir tudo" interrompido não prende mais a caixa:** se o programa fecha no meio,
  ao abrir de novo a operação aparece como falha, com o motivo (também na Sequência); o que
  já estava decidido fica, e dá para corrigir o resto e salvar.
- **Uma página com problema não derruba mais a caixa:** se a análise de uma folha falha, a
  caixa termina e só aquela folha sai sinalizada, como crítica: "a análise falhou nesta
  página", com pedido de conferência humana. Não pede redigitalização, não conta como
  ilegível no relatório da caixa e a folha continua na entrega se a imagem abre. O
  diagnóstico registra o tipo do erro, sem conteúdo
  ([ADR-0036](docs/adr/0036-retomada-e-falha-isolada-por-pagina.md)).
- **Um processo de análise que morre** (falta de memória, por exemplo) não leva mais a
  caixa: as páginas em andamento são refeitas uma a uma, a que derruba o processo de novo
  sai sinalizada e a análise volta a usar todos os núcleos. Acima de 20 quedas, a análise
  para com esse motivo.
- **Imagem sem DPI e com um lado de poucos pixels** não ocupa mais gigabytes de memória na
  análise nem ao ser girada.

### Segurança

- O token da API é comparado em tempo constante.
- `filelock` atualizado por causa de avisos de segurança. O aviso aberto do Pillow 13.0.0
  (`ImageMath`) não atinge o programa, que não usa esse módulo; a análise está em
  [Segurança e privacidade](docs/seguranca-e-privacidade/index.md).

### Alterado

- **Camada de aplicação sem importar adaptadores:** formatos aceitos e exibição de
  caminhos passam para o domínio, a máscara de caminhos para `application/masking.py` e a
  criação dos modelos para `application/services.py`, atrás do protocolo `PageTools`. O
  teste de arquitetura passa a vigiar `application`, com `services.py` como única exceção.
- **Busca de duplicadas mais rápida:** o veto pelo número da folha (números diferentes,
  lidos com confiança) vem antes da comparação alinhada, que é a parte cara. As
  sinalizações são as mesmas.
- **Liberações que acompanham o tamanho da caixa:** os três primeiros processos saem um a
  um; depois, uma liberação nova só quando as páginas prontas crescem 10%. Perto do fim de
  uma caixa grande, os processos chegam em grupos, e a análise deixa de gastar tempo
  remontando o relatório a cada processo.

## [1.3.0] — 2026-11-20

### Adicionado

- **Salvar caixa no painel:** grava a versão corrigida da caixa sem passar pela Sequência
  ou pelo Relatório, com as mesmas travas de "Salvar correções", e gera o relatório das
  caixas concluídas.
- **Aprovar na página ampliada da Sequência:** botão **Aprovar** e atalho **A** aprovam as
  sinalizações pendentes da página e passam para a seguinte, sem fechar o zoom.
- **Defeito de origem com ressalva:** na página ampliada da Sequência, **Defeito de
  origem** (atalho **O**) aceita a página como está com uma ressalva escrita; no painel,
  **Aprovar tudo (defeito de origem)** faz o mesmo em todas as sinalizações sem decisão
  da caixa, com uma ressalva para todas. Página faltando pede confirmação num alerta
  próprio, com a lista de pastas e folhas; confirmada, o relatório da caixa lista a pasta
  e as folhas que faltam. É uma operação em lote do motor
  ([ADR-0031](docs/adr/0031-aprovar-tudo-como-operacao-em-lote.md)): o pedido de operação
  aceita decisão sem regra, ressalva (`note`) e `include_missing`; as decisões ficam fora
  da coleta do beta e se desfazem de uma vez. A ressalva aparece no Relatório ("Defeitos de origem, para o
  cliente", com as páginas faltando à parte, por pasta) e na coluna nova `note` do
  `findings.csv`.
- **Revisão por pasta:** a fila abre na primeira pasta com pendência, com seletor de pasta
  (pendências de cada uma), nome da pasta no alto, progresso da pasta e **Próxima pasta**;
  "Todas as pastas" mantém a fila única da caixa.

### Alterado

- **Relatório da caixa tipifica os defeitos de imagem** ([ADR-0030](docs/adr/0030-defeitos-de-imagem-tipificados-no-relatorio-da-caixa.md)):
  "Páginas ilegíveis" fica só para arquivo corrompido; desfoque, exposição ruim e
  resolução abaixo do exigido saem cada um com o seu nome no PDF e em campos novos e
  opcionais do contrato (`processes[].defects`, `totals.defects`). Relatórios antigos
  continuam válidos; a Gestão não muda.

### Corrigido

- **Relatório por caixa não saía com a caixa tratada:** sinalização baixa sem decisão
  ("página quase branca", "completude não verificável") segurava a conclusão, embora a
  regra de revisão já a trate em massa. Agora só médio ou acima sem decisão segura, e o
  cartão diz o que falta decidir em cada caixa em vez de "Nada novo".

- **Checagem de quebra de contrato na CI** volta a funcionar: o oasdiff 1.10.25 não lia o
  contrato OpenAPI 3.1 (`exclusiveMinimum` numérico) e reprovava todo pull request antes de
  comparar. Passa para o 1.39.0, que lê o 3.1 e continua acusando quebra (rota removida sem
  depreciação, por exemplo).

## [1.2.0] — 2026-11-20

### Adicionado

- **Caixa de regressão** (`tools/bench_box/`, [documentação](docs/testes/caixa-de-regressao.md)):
  1.000 páginas reais do RVL-CDIP com problemas inseridos, geradas byte a byte com semente
  fixa; `score_box.py` confere o relatório contra o gabarito (par de duplicata e cópia
  certa separados, correções automáticas em página limpa, lacunas maiores que o documento,
  "fora de ordem" falsos, folhas perdidas pelo `manifest.csv`, tempo e ângulo de
  inclinação por página) e reprova contra a base; `time_pages.py` cronometra cada página
  em série. Base da 1.1.0 em `baseline-1.1.0.json`: 296 de 318 problemas achados.

### Corrigido

- **Folha em branco com transparência do verso ou gradiente de luz** deixa de ser lida
  como "verso numerado" (ADR-0025): só conta como escrito a caixa com tinta de verdade.
  Caixa sem tinta com contraste acima da transparência é "traço fraco" (possível número a
  lápis claro) e deixa a branca para revisão, nunca para remoção. `blank_page` 1.2.0,
  parâmetros `writing_min_ink`, `writing_min_pixels` e `faint_min_delta`.
- **Duplicata redigitalizada** (ADR-0026): a comparação alinha as duas páginas (giro de
  ±3° e deslocamento) antes de medir a semelhança e confere a tinta numa máscara de 512 px
  (formulário repetido com preenchimento diferente não é duplicata); números de folha
  diferentes lidos com confiança vetam o par; a cópia exata é achada pelo hash do raster,
  mesmo com pouca tinta. Com nitidez parecida sai a segunda ocorrência; se a primeira for
  claramente pior, sai ela e a outra ocupa a posição dela no lote corrigido
  (`params.keep_position`). `duplicate_page` 1.1.0, parâmetros novos
  `candidate_min_similarity`, `max_ink_difference`, `sharpness_margin` e
  `numbering_veto_confidence`; `min_similarity` 0,96, `max_hash_distance` 80,
  `min_ink_coverage` 0,002.
- **Página com borda preta** (ADR-0027): desfoque, exposição e o classificador de
  orientação medem a vista de conteúdo, sem as faixas que `black_borders` sinalizaria; a
  inclinação mede essa vista já de pé. O desfoque também tira da medida os componentes de
  tinta grandes e sólidos (faixa estreita, tarja). Acaba o desfoque falso, com pedido de
  redigitalização, em página com borda, e a página girada com borda deixa de passar como de
  pé. `blur` 1.2.0 (parâmetros `solid_min_area` e `solid_min_solidity`), `exposure` 1.1.0,
  `orientation` 1.3.0.
- **Rotação errada em página muito inclinada:** acima de 2° de inclinação, com confiança de
  pelo menos 0,3, o classificador de orientação também lê uma cópia endireitada e vale a
  leitura mais confiante; de pé, a inclinação medida antes não é medida de novo.
  `orientation` 1.4.0, parâmetros `deskew_before_orient` e `deskew_min_confidence`.
- **Inclinação sem evidência** (ADR-0028): abaixo de confiança 0,1 a inclinação não é
  sinalizada; até 0,3 vai para revisão, sem correção automática. `skew` 1.2.0, parâmetros
  `min_flag_confidence` e `min_auto_confidence`.
- **Página com pouca tinta** (de 0,3% a 1% de tinta) deixa de ser ponto cego: inclinação e
  desfoque passam a medi-la e a orientação propõe rotação a partir de `review_threshold`,
  sempre para revisão e fora da linha de base do lote. A página que já é "quase branca" não
  recebe esses avisos; a inclinação só é sinalizada nela acima de 3°. `skew` 1.3.0
  (`review_min_ink_coverage`, `low_ink_min_angle`), `blur` 1.3.0
  (`review_min_ink_coverage`), `orientation` 1.5.0.
- **Plano B do detector de escritos** não devolve mais o fundo: caixa que cobre mais da
  metade do recorte ou encosta em 3 bordas dele é gradiente de luz, não escrito. A leitura
  da região da numeração também descarta caixa encostada na borda da página, como a busca
  nos quatro cantos já fazia.
- **Lacuna implausível na numeração** (ADR-0029): salto com mais folhas faltando que o
  próprio documento (a partir de 10) ou que `max_gap_sheets` (perfil, padrão 50) vira
  `numbering_review` ("Salto de fls. 20 para 1021: leitura de numeração duvidosa"), nunca
  "Faltam fls.". Leitura isolada fora da sequência das vizinhas (20, 2019, 22) é descartada
  e o documento é resolvido de novo; a página fica "ambígua" na Sequência. Numeração com
  salto implausível não propõe reordenação automática: o documento fica na ordem do
  arquivo e vai para revisão. `out_of_order`, `missing_page` e `numbering_review` 1.3.0;
  parâmetros de perfil `max_gap_sheets` e `min_implausible_gap`.

### Desempenho

- **Inclinação em três passadas** (um quarto da resolução, metade e cheia) sobre `uint8`,
  com a projeção por `cv2.reduce`: a medida cai de cerca de 0,13 s para 0,04 s por página,
  sem mudança de detecção na caixa de regressão. O 0° é medido com um giro mínimo nas
  passadas grossas (sem isso a busca reduzida voltava para 0°), e a passada final parte do
  pico refinado da passada do meio. `skew` 1.4.0.
- **Metadados do PNG sem segunda decodificação:** o EXIF é procurado pelos cabeçalhos dos
  blocos do arquivo; antes o Pillow decodificava a imagem inteira só para isso (cerca de
  20 ms por página). TIFF e JPEG não mudam.
- **Recorte do canto da numeração** em PNG rápido e só quando vai ser usado (antes, em
  compressão máxima e às vezes duas vezes). O detector de escritos calcula a nota de cada
  contorno só no retângulo dele, com o mesmo resultado.

## [1.1.0] — 2026-11-18

### Adicionado

- **Corrigir pasta** e **Corrigir tudo** (ADR-0024): na revisão, o topo da fila tem os
  dois, com a pasta da sinalização que está na tela; no painel, Corrigir tudo; na
  Sequência, o botão por documento passa a se chamar Corrigir pasta (antes "Corrigir
  tudo", que corrigia só aquela pasta). O progresso aparece ao lado do botão, com
  **Desfazer** no fim.
- **Durante a análise:** Corrigir pasta vale para qualquer pasta pronta, e Corrigir tudo
  para as pastas prontas ("Corrigir tudo (pastas prontas)", operação marcada
  `partial`). Antes, as duas respondiam 409 até a passada final. As decisões passam pela
  passada final como as individuais.
- **Decidir semelhantes:** no painel da sinalização, a mesma decisão (aprovar, retrabalho
  ou defeito de origem) em todas as pendentes da mesma categoria, nesta pasta ou na caixa,
  com confirmação e desfazer em lote. Exemplo: aprovar toda "Resolução abaixo do exigido"
  de uma caixa sem DPI gravado. Página faltando não entra. A API aceita `rule` (só uma
  regra) e `action` no pedido de operação em lote; contrato 0.19.0, migração 0013.

## [1.0.1] — 2026-11-18

### Adicionado

- Bench de orientação (`tools/bench_orientation.py`): roda o mesmo caminho da análise
  (raster de análise, página quase branca, classificador e decisão da regra) numa pasta
  de páginas com gabarito (`arquivo`, `angulo_real`) e conta cada desfecho: correção
  automática certa ou errada, sugestão para revisão, página certa girada por engano e
  página girada sem sinalização (erro silencioso). `--set` testa outro valor de
  parâmetro sem mudar o perfil.

### Corrigido

- Orientação (regra 1.1.0): página manuscrita com pouca tinta (abaixo de
  `min_ink_coverage`, 1%) deixava de ser classificada e passava girada sem aviso. Agora
  ela é classificada e a rotação é proposta para revisão quando a confiança chega a
  `auto_threshold`, nunca no "Corrigir tudo". Só a página branca (novo
  `blank_ink_coverage`, 0,3%) fica sem classificar; o verso só com carimbo continua sem
  sinalização. No kit público, as silenciosas caem de 13 para 11.
- Orientação (regra 1.2.0): confiança baixa virava "página certa". Quando nenhuma
  rotação passa de `review_threshold` e a probabilidade de 0° fica abaixo do novo
  `upright_min_probability` (0,5), a página vai para revisão como **orientação
  incerta**, com a rotação mais provável sugerida e nunca no "Corrigir tudo". No kit
  público, as giradas sem sinalização caem de 11 para 3, sem nenhuma correção automática
  errada; 5,7% das páginas de pé passam a ir para revisão. A conformidade aceita a
  orientação incerta na página muito inclinada (`skew` → `orientation` em
  `co_occurrence`).
- Numeração por imagem: o reconhecedor errava dígitos com confiança alta ("1990" no
  lugar de "1920") sem o valor certo entre as leituras, e o filtro de confiança 0,3
  descartava a segunda leitura dele. A troca 1↔7 virou uma tabela configurável no perfil
  (`numbering.confusions`: 1↔7, 2↔9, 0↔9, 3↔5, 7↔9 e 0↔6, peso 0,5); a confiança mínima
  vale só para a melhor leitura; ficam até cinco leituras, as do reconhecedor primeiro.
  No ARDIS, dos 20 erros reais com confiança alta, o valor certo passa a chegar ao
  resolvedor em 16 (antes, nenhum). O bench de numeração ganha `--reader` (mede o que o
  resolvedor recebe) e `--top`. O resolvedor passa a contar a lacuna entre duas folhas
  sem montar a lista das que faltam (`gap_size`): com cinco leituras por marca, a lista
  custava cerca de 45 ms por página.
- Sequência (regras 1.2.0): um erro consistente do reconhecedor virava sequência
  plausível (1920 a 1925 lidas como 1990 a 1995, todas com confiança alta, aceitas sem
  sinalização). A checagem de documento manda o documento para revisão
  (`numbering_review` na primeira página) quando todas as folhas têm um dígito em comum
  que a tabela de trocas diz poder ser um dígito menor, com a numeração alternativa na
  mensagem; opcionalmente, quando a numeração começa depois de
  `numbering.max_first_folio`. Documento que começa em fls. 1 nunca cai nela.
- Numeração por imagem: acima de `high_confidence` (0,85), o PP-OCRv5 erra 1,8% no
  ARDIS; a confiança já é calibrada, então o limiar é que estava baixo. Novo
  `numbering.image_high_confidence`, que substitui `high_confidence` nas marcas lidas
  da imagem; o `sos-piloto` usa 0,98 (erro de 0,7% acima disso). Uma leitura errada com
  0,94 deixa de confirmar lacuna ("Faltam fls. 1996 a 1998", com ação física) e vai para
  o revisor. O bench de numeração ganha `--reliability`.
- Programa desktop: em computador mais lento o `QA.exe` pedia token de acesso, que no
  desktop não existe. A ponte da janela guardava a janela num atributo público, e a
  pywebview descia por ele nos objetos nativos do WebView2 (cada um falhando fora da
  thread da interface, os erros `CoreWebView2 can only be accessed from the UI thread`
  no `qa.log`) ao montar `window.pywebview.api`; a ponte passava dos 3 s que a interface
  esperava e ela caía na tela de token. As pontes agora só expõem métodos, e a interface
  espera a pywebview terminar quando ela já está na página (até 30 s), sem tomar o
  `api: {}` vazio do começo por ponte pronta. Contorno na 1.0.0: `QA.exe --browser`.
- Build Windows local (`deploy/windows/build.ps1`): no Windows PowerShell 5.1,
  `$env:VITE_API_URL = ""` apaga a variável e a interface saía apontando para `/api`
  (o programa abria em "Não foi possível falar com o motor — 404"). O build passa o
  valor vazio por `ui/.env.production.local` e recusa interface compilada com `/api`.
  O pacote do CI (PowerShell 7) não era afetado.

## [1.0.0] — 2026-11-12

Primeira versão do piloto: programa desktop portátil para Windows 10 e 11 (64 bits), sem
instalação nem administrador, com o mesmo motor e a mesma interface da demonstração.

### Adicionado

- Manual do conferente (`docs/operacao/manual-do-conferente.md`): conferir uma caixa do
  começo ao fim e treinar com a caixa de exemplo do pacote (`samples\lote-exemplo`), com
  o resultado esperado. O roteiro desktop de ponta a ponta segue o manual nessa caixa.
  Tela de atalhos dentro do programa: tecla **?** em qualquer tela (ou **Atalhos** no
  topo), com os atalhos da tela atual primeiro.
- Voltar versão: a versão nova copia o banco para `data_dir/atualizacoes` antes de
  migrá-lo (as cinco mais recentes) e registra cada versão que abriu o banco (migração
  0012); a versão anterior aberta com um banco mais novo não mexe em nada e mostra a
  tela **Versão anterior do programa**, que restaura a cópia de antes da atualização
  guardando o banco da versão nova ao lado (`qa backup restore --before-update` pela
  linha de comando). Guia "Atualizar e voltar de versão" e LEIA-ME do pacote.
- Versão por máquina: cada máquina grava versão e última abertura em
  `reports_dir/maquinas/` ao abrir e a cada hora; a Gestão mostra a versão instalada, a
  última abertura e marca a estação **desatualizada** (comparação SemVer), mesmo sem
  relatório. A versão do programa aparece no topo da interface.
- Metadados do Decreto no lote corrigido (ADR-0020): cada TIFF entregue preserva as tags
  técnicas do original byte a byte (do JPEG e PNG, as de captura do EXIF), a tag
  Software registra o que o programa fez com a página e DateTime passa a ser a da
  correção só na página corrigida; os campos do Decreto vão num XMP (Dublin Core e o
  espaço de nomes do programa) e em `metadados/<processo>.json` com valor e origem de
  cada campo (`delivery-metadata.schema.json`); `hashes.sha256` lista o SHA-256 de cada
  arquivo entregue. O perfil escolhe onde vão os campos (`delivery_metadata`, padrão nos
  dois) até a coordenação confirmar o formato com o cliente.
- Backup do banco: o programa desktop copia o banco local (decisões e auditoria) pela
  API de backup do SQLite uma vez por dia e ao fechar, para
  `backup_dir/<máquina>/<usuário>` (nova chave, `QA_BACKUP_DIR`), guardando as 14 mais
  recentes; sem a pasta, ou com ela fora do ar, em `data_dir/backups`, com aviso no
  Diagnóstico e nova tentativa depois de uma hora. `qa backup list`, `now` e
  `restore` (também no `QA-suporte.exe`): restaurar exige o programa fechado, confere a
  integridade e a versão da cópia e guarda o banco atual ao lado.
- Trava por caixa (ADR-0019): abrir um lote por pasta trava cada caixa num arquivo em
  `reports_dir/travas` (sem a pasta, ou com ela fora do ar, só neste computador), com
  conferente, máquina e horário, renovado a cada minuto e apagado quando a caixa é
  concluída. Outra máquina recebe 409 com "Caixa 0412 em conferência por fulano, na
  máquina X, desde 14:05"; trava sem renovação há mais de dez minutos pode ser assumida
  (`take_over`), com registro na trava, no histórico da pasta e no banco; a máquina que
  perdeu a caixa vê o aviso no painel. `GET /batches/{id}/box-locks`, capacidade
  `box_locks`, migração 0011, contrato 0.18.0.
- Permissões e histórico de configuração: perfis e ajustes das digitalizadoras só com o
  token de administrador fora da demonstração (403 sem token configurado); campos
  bloqueados na tela até destravar; toda mudança (perfil e este computador) entra no
  histórico com quem, quando, antes e depois (`GET /config-history`, migração 0010),
  mostrado em Configurações e gravado no resumo de configuração de cada lote
  (`configuracao.json`, também no lote corrigido). Contrato 0.17.0.
- Folha inserida depois: arrastar o arquivo para a Sequência (no ponto certo ou em
  "Adicionar folha") guarda a folha na área de complementos do lote (nunca na pasta
  original), analisa com a linha de base do lote, lê o número, sugere a posição por ele,
  resolve a sequência de novo (a lacuna fecha) e gera versão nova do relatório da caixa;
  remover desfaz, com auditoria (contrato 0.16.0, migração 0009).
- Liberação por processo (ADR-0018): cada processo fica pronto para conferir assim que é
  analisado (relatório parcial com a mediana do que já foi analisado, sem duplicata);
  fila no painel (pronto, analisando, na fila) e evento `document_ready`; passada final
  com a duplicata, mesclada sem perder decisões, numeração digitada nem ordem manual, e
  "reavaliar" no processo já conferido que ganhou achado novo. Corrigir tudo, salvar e
  relatório por caixa esperam a passada final (contrato 0.15.0, migração 0008).
- Leitor de numeração: alternativa com 1 e 7 trocados (metade da confiança) para o
  resolvedor decidir pela sequência; corrige o cenário de intercalação no Windows.
- Tela de Gestão: lê os relatórios por caixa de `reports_dir` (todas as máquinas) ou, sem
  ela, os deste computador; por conferente → caixas → processos, estado da pendência,
  filtro por dia, semana ou mês com totais, PDF do relatório e versão do programa em
  cada máquina. Sem tempo por caixa nem ranking. `GET /management` e
  `/management/report.pdf` (contrato 0.14.0, `management.schema.json`).
- Relatório por caixa: ao salvar (ou sob pedido), cada caixa concluída gera o relatório
  com páginas faltando e ilegíveis de cada processo, ou "Nenhuma pendência", em JSON
  (`box-report.schema.json`) e PDF (ReportLab, BSD-3-Clause, no ADR-0004), na pasta de
  saída e em `reports_dir` (nova chave, para a Gestão). Versão nova só quando as
  pendências mudam; as anteriores ficam guardadas (migração 0007). Rotas
  `/batches/{id}/box-reports` e `/box-reports/{id}.pdf` (contrato 0.13.0); cartão na tela
  de Relatório; o teste de fumaça do pacote confere o PDF.
- Folha em branco depende da numeração (`blank_page` 1.1.0): folha com numeração (do
  `numbering.json` ou qualquer escrito na região, inclusive riscado) nunca é branca; em
  página quase vazia, com os modelos, o leitor procura escrito nos quatro cantos. Os
  cinco casos sintéticos em `tools/synth/numbering.py brancas`.
- Coleta do beta (porta `FeedbackStore`, adaptador `SqliteFeedbackStore`): numeração
  digitada e decisão de orientação do garantidor viram exemplo rotulado só nesta máquina
  (recorte ou miniatura, rótulo e o que o modelo disse), com retenção por perfil
  (`feedback.enabled`, `feedback.retention_days`; ligada no perfil do piloto).
  `qa feedback export` gera o pacote para o ajuste fino; `qa beta report` calcula as
  métricas do piloto do banco local (`beta-report.schema.json`), com as contagens de cada
  lote guardadas antes da retenção (migração 0006). `QA-suporte.exe` atende os comandos
  `admin`, `beta`, `feedback`, `rules` e `validate-*`.
- Tela de Sequência: digitação rápida embaixo de cada página (Enter grava e vai para a
  próxima com dúvida, Tab passa, Esc volta; gravações em fila), recorte da região onde a
  numeração foi lida, arrastar e Alt + setas para reordenar (ordem do revisor no lote
  corrigido), **Voltar à ordem do arquivo** e **Desfazer**/Ctrl+Z. Roteiro desktop
  resolve um documento de três folhas sem número só no teclado
  (`tools/synth/numbering.py sequencia`).
- Tela de Sequência, motor: `PUT /batches/{id}/documents/{doc}/numbering` (caso de uso
  `set_manual_numbering`) grava numeração digitada (`null` desfaz) e ordem escolhida pelo
  revisor (`manual_order`, com revisor e horário; `null` desfaz), valida tudo antes de
  gravar e devolve o documento com estado, ordem e lacunas recalculados. A ordem manual
  vale no lote corrigido (contrato 0.12.0, migração 0005).
- Numeração lida da imagem (ADR-0015): sem `numbering.json` no lote, a análise procura o
  número de folha escrito à mão no canto da página já de pé (detector PP-OCRv5 com plano
  B por componentes conexos, separação de números lado a lado, riscado por geometria e
  reconhecedor PP-OCRv5 restrito ao vocabulário de folha; TrOCR como alternativa). Perfil
  `numbering`: `regions`, `struck_threshold`, `recognizer`, `min_height_mm`,
  `read_from_image`. Relatório com `numbering.source`, `numbering.marks` (o que foi lido)
  e `numbering.typed` (o que o revisor digitou); re-resolução usa as marcas gravadas;
  recorte da região em `GET /pages/{id}/numbering-crop` (contrato 0.11.0).
- Numeração manuscrita sintética (`tools/synth/numbering.py`): oito cenários do leitor por
  imagem e recortes rotulados, com fontes manuscritas OFL versionadas; bench dos
  reconhecedores (`tools/bench_numbering.py`: acerto exato, entre as três leituras,
  ambíguo e tempo).
- Rotação na revisão: botões e atalhos Q, E e W giram a cópia da página (somando ao giro
  já aplicado); cada giro é decisão auditada numa sinalização `orientation` (a do modelo
  ou uma nova) e vai para o lote corrigido. `PUT /pages/{id}/rotation` (contrato 0.10.0).
  Miniaturas da fila mostram a cópia corrigida.
- Orientação da página (ADR-0014): regra `orientation` com o classificador
  PP-LCNet_x1_0_doc_ori (porta `OrientationClassifier`); rotação automática acima de 0,90
  e sugerida para revisão entre 0,60 e 0,90 (fora do "Corrigir tudo"); inclinação medida
  numa vista girada em memória; página quase branca não é classificada. Base sintética com
  páginas giradas, com pouco texto e só com carimbo; conformidade com os modelos.
  `qa analyze --models`.
- Diagnóstico (ADR-0016): erros do motor, dos trabalhos de fundo, da abertura e da
  interface (error boundary, `window.onerror`, promessas rejeitadas), sem imagem nem texto
  de documento e com caminhos mascarados; agrupamento por assinatura; pasta compartilhada
  (`diagnostics_dir`); `qa admin token` (hash scrypt só no arquivo da máquina); rotas
  `/admin/diagnostics/*` com `X-Admin-Token` e bloqueio após cinco erros; tela com
  cartões, gráfico por dia, filtros, detalhe, resolver e exportar pacote (contrato 0.9.0,
  migração 0004).
- Modelos embarcados: `models.lock.json` (orientação PP-LCNet_x1_0_doc_ori, detector
  PP-OCRv5_mobile_det, reconhecedores trocr-small-handwritten e PP-OCRv5_mobile_rec, com
  origem fixada por commit, licença e SHA-256), `tools/models/fetch.py` (download só no
  build), conferência ao abrir com bloqueio da análise (503) e `models` em `/health`,
  chave `models_dir`, adaptador `OnnxRuntimeModel` (uma sessão e uma thread por
  processo). Dependências `onnxruntime` (MIT) e `tokenizers` (Apache-2.0). Fichas dos
  modelos em `docs/modelos/`.
- Build Windows (`deploy/windows/`): spec do PyInstaller em modo pasta com `QA.exe`
  (janela) e `QA-suporte.exe` (console), script `build.ps1`, workflow em `windows-latest`
  com testes e conformidade em Windows, teste de fumaça e zip com SHA-256.
  `--self-test` analisa o lote de exemplo do pacote (`tools/synth selftest`), confere o
  gabarito e mede o custo por página. `QA_SYNTH_FONT_DIR` para gerar lotes fora do Linux.
- Tela de Configurações no programa desktop (capacidade `settings`): aba
  **Digitalizadoras** com cada regra por perfil e estação, a origem de cada valor e
  "voltar ao herdado"; aba **Este computador** com pastas, estação padrão, recursos e log.
  Valor inválido é recusado antes de salvar. `GET`/`PUT /settings` (422 com `problems`
  por chave), `GET /profiles/{id}/rules` (contrato 0.8.0).
- Parâmetros de regra são conferidos pelo tipo e pela faixa do manifesto (antes só o nome).
- Programa desktop (ADR-0011): `python -m qa_engine.entrypoints.desktop` abre o motor em
  `127.0.0.1` numa porta livre, com token novo a cada abertura, e a interface numa janela
  pywebview; o token vai pela ponte da janela. Uma instância por usuário (a segunda
  abertura traz a janela existente). Sem WebView2, abre no navegador com código de uso
  único (`POST /session/exchange`, contrato 0.7.0). Checagem do cabeçalho `Host`. Log em
  arquivo com rotação e caminhos mascarados; arquivo de queda. `--headless`, `--browser`,
  `--set chave=valor`. Fluxo de ponta a ponta no CI (`ui/e2e/desktop.cjs`).
- `GET /health` informa `mode` (`cloud`, `desktop`, `server`) e `capabilities`;
  `GET /session` devolve o usuário do sistema como revisor no programa desktop
  (contrato 0.6.0). A interface decide o que mostrar pelas capacidades: "Abrir lote" com
  caminho da pasta e estação, "Salvar na pasta de saída", sem tela de entrada quando o
  revisor vem do sistema. O mesmo build serve todos os modos.
- Lote local lido no lugar (ADR-0013): `POST /local-batches` (só no programa desktop),
  raízes permitidas (`allowed_roots`), espera até a pasta parar de mudar, retrato com
  SHA-256 antes da análise e conferência antes de gravar (409 se o original mudou),
  caminhos longos e de rede no Windows (`\\?\`). Estado do lote com `source` e `stage`.
  Contrato 0.5.0. Porta `BatchFolder`, adaptador `LocalFolderSource`, migração 0003.
- Lote corrigido em pasta (`destination: folder`): `output_dir/<lote>-corrigido-<data-hora>`,
  gravado numa pasta temporária e renomeado só no fim (`FolderTiffWriter`). O lote
  corrigido (pasta ou zip) passa a levar `report.json`, `findings.csv` e `decisions.csv`.
- Configuração em camadas (ADR-0012): padrões, arquivo da máquina, arquivo do usuário,
  variáveis `QA_*` e argumentos, validada contra `contracts/schemas/settings.schema.json`.
  Chaves novas: `output_dir`, `temp_dir`, `allowed_roots`, `default_station`,
  `batch_settle_seconds`, `retention_days`, `max_memory_mb` e `log_level`. O arquivo da
  máquina pode travar chaves. Configuração inválida para o programa com a chave, a origem
  e o valor esperado. Porta `SettingsSource`, adaptadores `LayeredSettings` e `AppPaths`.
- `docs/referencia/configuracao.md`, gerada do esquema.
- Ajustes da digitalizadora por estação: `stations[].id` e `stations[].overrides` no
  perfil (`enabled` e `params` por regra), aplicados depois de `detectors`. Cada página é
  julgada com os parâmetros da sua estação; `page.station_id` no relatório. Estação padrão
  do computador para arquivos sem equipamento. Perfil `sos-piloto`.
- Cada lote grava a cópia do perfil efetivo (`profile.json`); decisões e reanálises usam
  essa cópia.
- A suíte de conformidade roda com `completo`, `demo` e `sos-piloto`.
- `tools/docs/gen_reference.py` gera `docs/referencia/api.md`, `perfis.md` e `cli.md` do
  contrato, dos manifestos e do analisador de argumentos.
- `tools/docs/check_docs.py` e lint de Markdown na CI: link relativo quebrado,
  referência gerada desatualizada ou documentação fora de `docs/` reprovam o build.
- Demonstração no celular (ADR-0010): o motor serve a interface na mesma origem
  (`QA_UI_DIR`); lote de demonstração pronto no servidor (`QA_DEMO_DIR`,
  `tools/synth showcase`, rotas `GET /demo-batches` e `POST /demo-batches/{name}`); tela
  de partida que espera o motor acordar; botão "Ampliar" nas miniaturas; escolha de
  imagens no celular; roteiro `ui/e2e/celular.cjs` (Pixel 7 e iPhone 13) na CI.
- Perfil `completo` (todas as regras), usado pela conformidade e pelas métricas.
- `GET /health` informa `auth_required` e `demo_batches` (contrato 0.4.0).
- Caso de conformidade "lacuna grande no fim do documento".

- "Corrigir tudo" num documento ou no lote inteiro: decide `correct` em todas as
  sinalizações pendentes com correção automática (endireitar, girar, espelhar, recortar
  bordas, brilho e contraste, pontilhado, cinza, remover página em branco, reordenar pela
  numeração). Página faltando, defeitos que exigem redigitalizar e duplicatas ficam
  pendentes, com o motivo. Progresso real, decisões com revisor, horário e
  `operation_id`, e desfazer em lote só do que a operação aplicou (ADR-0009).
- Lote corrigido para baixar: `.zip` com a mesma estrutura de pastas, ordem final,
  removidas fora, versão corrigida mais recente, arquivos renumerados, TIFF Deflate (sem
  perda) com o DPI do original e `manifest.json`/`manifest.csv`. Recusado enquanto houver
  página faltando sem decisão.
- Tela de sequência: faixas "Antes" e "Depois" com marcas do que mudou ("endireitada
  2,3°", "movida da posição 7 para a 6", "removida: em branco", "precisa redigitalizar"),
  tela de carregamento com progresso real, "Salvar correções" e "Desfazer correções";
  cartão de página faltando com três decisões (retrabalho, defeito de origem, aprovar
  mesmo assim); zoom com duplo clique ou Z, alternância Original/Corrigida e teclado.
- "Corrigir o lote inteiro" no painel e na revisão; "Baixar lote corrigido" no relatório.
- Contrato 0.3.0: rotas `bulk-corrections`, `corrected-plan`, `corrected-batch` e os
  esquemas `bulk-correction*`, `corrected-*`; `Decision.operation_id`.
- Especificação `docs/especificacoes/corrections.md` e ADR-0009.

### Alterado

- `skew` e `blur` 1.1.0: página quase branca (cobertura abaixo de 0,01) não é avaliada.
- `corrupted_file` 1.1.0: arquivo bloqueado por outro programa, sem permissão ou em rede
  que caiu vira "arquivo inacessível", com a correção "abrir o lote de novo".
- `workers` automático passa a ser núcleos − 1 (mínimo 1), limitado pelo teto de memória
  (`max_memory_mb`); antes eram todos os núcleos.
- Documentação reorganizada numa pasta só, em português (ADR-0017): `spec/` virou
  `docs/especificacoes/`, `docs/guides` virou `docs/guias`, `docs/architecture` virou
  `docs/arquitetura` (agora no formato arc42), `docs/reference` virou `docs/referencia` e
  os `README.md` das pastas viraram páginas de `docs/`. Páginas novas: visão geral,
  princípios, casos de borda, operação, modelos, segurança e privacidade, licenças de
  terceiros e testes. O `README.md` da raiz ficou curto e aponta para `docs/`.
- Os manifestos das regras e `detector-manifest.schema.json` apontam para
  `docs/especificacoes/`.
- Entrada só com o nome do revisor; o token fica dormente e aparece quando o motor
  exige (`QA_API_TOKEN`).
- Perfil `demo` com foco em página faltando, em branco, torta e sem nitidez; bordas
  pretas, exposição, resolução e duplicata desligadas (o código continua).
- Imagem Docker única (interface + motor + lote de demonstração), com `QA_WORKERS=1`; o
  servidor aceita a porta de `PORT`.
- Barra de navegação em duas linhas e alvos de toque de 44 px no celular.

- A versão corrigida de uma página passa a ser o original com **todas** as correções de
  imagem decididas, em ordem canônica; antes, cada correção partia do original e a última
  sobrescrevia as outras. O log `corrections.jsonl` ganhou formato novo (cadeia e versão).
- A decisão individual saiu do `app.py` para o caso de uso `CorrectionService`.

- Interface web (`ui/`): envio de pasta ou `.zip`, progresso ao vivo, painel do lote, fila
  de revisão pelo teclado (A, C, R, O, setas, espaço, Ctrl+Z, 1–4, N) com zoom
  OpenSeadragon e área do defeito destacada, antes e depois da correção, sequência do
  documento com canto da numeração ampliado e reordenação, metadados editáveis, relatório
  e ordem de retrabalho por estação, perfis. Tipos gerados do contrato (ADR-0008).
- Contrato 0.2.0: `DELETE /findings/{id}/decision` e
  `PUT /documents/{id}/metadata/{name}`, com o esquema `metadata-update`.

### Corrigido

- Fechar o programa com análise ou "Corrigir tudo" em andamento não derruba mais o
  processo no Windows: o banco espera a consulta em curso antes de fechar, e o trabalho
  interrompido pelo fechamento para sem registrar erro (o lote pode ser aberto de novo).
- Restaurar uma cópia do banco no Windows: o diário (WAL) é levado para dentro do banco
  antes da troca, em vez de apagar `-wal` e `-shm` em uso.
- A versão corrigida de uma página era reaproveitada comparando só as sinalizações da
  cadeia; agora compara também ação e parâmetros.
- Windows: a segunda abertura do programa não conseguia ler a porta da primeira (o
  trecho travado do arquivo não pode ser lido por outro processo); porta e segredo agora
  ficam em `instance.json`, separado da trava.
- A retenção apagava a pasta `root` do lote; agora apaga só a pasta de trabalho em
  `data_dir`, e a pasta de origem nunca é tocada.
- "Failed to fetch" no celular: respostas 401 e 500 sem cabeçalho CORS; origem
  configurada com barra no fim bloqueava tudo; endereço do motor gravado no aparelho
  sobrepunha o da publicação; motor dormindo no plano gratuito; processos de análise
  demais para 512 MB.
- Resolvedor de numeração: lacuna grande no fim do documento era tomada por leitura
  errada; agora vira página faltando (teto `w_gap_max`, `docs/especificacoes/sequencing.md` 1.1.0).
- Telas estreitas: faixas de miniaturas alargavam a página inteira.

- Leituras simultâneas na API compartilhavam a conexão SQLite sem lock e falhavam com
  `InterfaceError` sob carga (miniaturas da interface); teste de regressão incluído.

- Contrato OpenAPI 3.1 e 17 JSON Schemas 2020-12 (`contracts/`).
- Especificação independente de linguagem: layout do lote, 8 detectores de página,
  sequência e completude, pontuação e veredito, metadados (`docs/especificacoes/`).
- Motor de referência em Python com arquitetura hexagonal (`engine/`):
  - regras `corrupted_file`, `low_resolution`, `blank_page`, `black_borders`, `blur`,
    `skew`, `exposure`, `duplicate_page`, `missing_page`, `out_of_order`,
    `numbering_review` e `completeness_unverifiable`;
  - resolvedor de numeração de folhas por programação dinâmica (lida, inferida,
    renumerada, ambígua, ilegível, ausente; modos simples e frente e verso);
  - estados do documento, veredito do lote e amostragem determinística dos verdes;
  - metadados do Decreto 10.278/2020 (Anexo II) e técnicos (Anexo I);
  - correções automáticas aplicadas em cópia, com log e reanálise;
  - exportação de relatório JSON, CSV de sinalizações, CSV de metadados, JSON por
    documento e ordem de retrabalho por estação.
- API HTTP (FastAPI) com token, CORS, retenção de 24 h, SSE de progresso, decisões,
  correção de numeração e perfis; armazenamento SQLite com migrações em SQL puro.
- Linha de comando `qa` (`analyze`, `rules`, `validate-profile`, `validate-report`).
- Gerador da base sintética com gabarito e medidor de taxa de acerto (`tools/synth/`).
- Suíte de conformidade com gabarito versionado e tolerâncias (`conformance/`).
- Documentação MkDocs: ADRs 0001–0007, C4 em Mermaid, guias, glossário.
- Dockerfile do motor e integração contínua (lint, tipos, testes, conformidade,
  Spectral, oasdiff, build da documentação e da imagem).
