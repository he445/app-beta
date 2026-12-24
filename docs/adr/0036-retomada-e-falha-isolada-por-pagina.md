# 0036: Retomar ao abrir e isolar a falha na página

Status: aceito · Data: 2026-12-24 · Decisores: Everton Ferreira

## Contexto

Três falhas faziam o conferente perder trabalho ou parar:

- **Programa fechado no meio.** A análise e a correção em lote são trabalhos de fundo. O
  lote ficava em `processing` para sempre, e a operação em lote em `running`, que
  bloqueava outro "Corrigir tudo" e o salvamento. A saída era abrir a pasta de novo, como
  lote novo, sem as decisões já tomadas.
- **Uma página que o programa não sabe medir.** Uma exceção na análise de uma folha
  derrubava a análise da caixa inteira.
- **Um processo de análise que morre** (falta de memória, defeito numa biblioteca nativa):
  o pool de processos quebra e leva junto as páginas boas que estavam nele.

## Opções consideradas

1. Mostrar o erro e pedir para abrir a caixa de novo.
2. Guardar o estado da análise página a página e continuar de onde parou.
3. Refazer a análise ao abrir, com o mesmo identificador de lote e o perfil guardado com
   ele, e tratar a falha de uma página como resultado daquela página.

## Decisão

Opção 3. A análise é determinística e os identificadores saem do conteúdo: refazer dá as
mesmas sinalizações, e a mesclagem de liberações (ADR-0018) já preserva as decisões. A
opção 2 traria um formato de estado novo para manter, em troca de alguns minutos.

**Ao abrir**, antes da manutenção, `Engine.recover_jobs()`:

- marca como `failed` as operações em lote `queued` ou `running`, com o motivo. As decisões
  que elas já gravaram ficam. Não são retomadas: decidir sozinho pelo conferente depois de
  uma queda não é papel do programa;
- põe de volta na fila, do mais antigo ao mais novo, os lotes `queued` ou `processing`, com
  o mesmo identificador, o perfil gravado com o lote e a mesma estação (`station_id`,
  migração `0018`). Pasta que não volta em um minuto, arquivo
  que falta ou perfil que sumiu: o lote vira `failed` com o motivo e solta a trava.

A retomada nunca pede a trava da caixa. Se outra máquina a assumiu enquanto o programa
estava fechado, a trava continua dela. O retrato da pasta também é o de antes: arquivo
trocado enquanto o programa estava fechado continua barrando o salvamento.

**Liberação parcial não apaga o que já existe.** A retomada recomeça do primeiro processo;
um relatório parcial só é gravado quando já contém todos os processos do relatório que está
no banco.

**Falha na página fica na página.** `analyze_page_safely` transforma qualquer exceção em
resultado com a sinalização crítica "a análise falhou nesta página" (regra
`corrupted_file`), com correção `human_review`: o arquivo não é acusado de nada, não pede
redigitalização e não conta como ilegível no relatório da caixa (ADR-0030). Se a imagem
abre, a página segue no lote corrigido. O diagnóstico recebe o tipo do erro e o ponto do
código, sem a mensagem, que poderia trazer texto lido da folha.

**Processo que morre.** `Executor.map` ganha o parâmetro opcional `on_crash`. Quando o pool
quebra, as páginas em andamento são refeitas uma a uma, num processo só; a que derruba o
processo de novo recebe a mesma sinalização, e o paralelismo volta. Acima de 20 quedas a
análise para, com esse motivo: aí o problema é do computador, não das folhas.

## Consequências

- Fechar o programa, faltar luz ou reiniciar o Windows custa o tempo de analisar de novo,
  não as decisões.
- Não há limite de retomadas: caixa que derrubasse o programa inteiro a cada análise seria
  retomada a cada abertura. O isolamento por página e por processo é o que evita isso.
- Durante a retomada, o painel mostra a caixa em análise e a conferência continua sobre o
  relatório que já existia.
- Uma causa que derruba todas as páginas (um modelo que não carrega, por exemplo) deixa de
  aparecer como falha do lote: a caixa termina com todas as páginas sinalizadas. O
  diagnóstico registra até 50 páginas por análise.
- A numeração das migrações salta de `0014` para `0018` e a dos ADRs de `0031` para `0036`:
  os números do meio existem na versão web.
- O contrato não muda. Por isso o relatório da caixa não tem um campo para página não
  analisada: a linha própria só sai no processo que não tem outra pendência; nos outros, a
  página aparece na tela de Revisão e no `findings.csv`.
- `tests/test_resilience.py` cobre cada caso.
