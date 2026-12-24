# Liberação por processo

O conferente não espera a caixa inteira: cada processo (documento) é liberado assim que
fica pronto, e o resto da caixa é analisado enquanto ele trabalha (ADR-0018).

## Ordem e unidade

- A unidade de liberação é o **processo**: a sequência e a numeração só fecham com todas
  as páginas dele.
- Os processos entram na análise na ordem natural das pastas
  ([layout do lote](batch-layout.md)); os processos de análise pegam as páginas do
  primeiro processo antes das do segundo.
- O processo fica pronto quando a última página dele é analisada. O último processo da
  caixa sai junto com a passada final.

## Ritmo das liberações

Cada liberação remonta e regrava tudo o que já está pronto. Para o custo não crescer com o
quadrado da caixa, o motor libera:

- os três primeiros processos, um a um;
- daí em diante, quando as páginas prontas passam de 110% das que estavam na última
  liberação (`RELEASE_GROWTH`).

O começo da caixa continua saindo processo a processo; perto do fim de uma caixa grande, os
processos chegam em grupos. A regra depende só de contagem, nunca de relógio: a mesma caixa
libera sempre nos mesmos pontos.

## Relatório parcial

A cada liberação, o motor monta o relatório **dos processos prontos** e o grava sem fechar
o lote (`status` continua `processing`):

- regras de página com a mediana das páginas já analisadas; com menos páginas elegíveis
  que `min_batch_size`, os limites absolutos de cada regra;
- sequência, completude e metadados de cada processo pronto;
- **sem** duplicata entre páginas (fica para a passada final).

O status do lote traz `documents`: `ready` (prontos, na ordem) e `pending` (os que
faltam; o primeiro está em análise). O fluxo `GET /batches/{id}/events` emite
`document_ready` (`id`, `name`, `ready`, `pending`) para cada processo que fica pronto.

Enquanto a caixa é analisada, dá para decidir sinalizações, digitar numeração e
reordenar. Corrigir pasta, Corrigir tudo e Decidir semelhantes valem para os processos
prontos (ADR-0024); salvar o lote corrigido e gerar o relatório por caixa respondem 409
até a passada final.

## Passada final e mescla

Quando a caixa termina, o motor monta o relatório do lote inteiro (com a duplicata) e o
mescla com o gravado:

1. Sinalização com o mesmo identificador herda a decisão gravada.
2. Sinalização decidida que a passada final não repetiu continua, com a decisão (era
   uma decisão de pessoa).
3. Metadados confirmados pelo revisor continuam confirmados.
4. Numeração digitada e ordem manual são reaplicadas (re-resolução da sequência).
5. Processo que tinha alguma decisão e ganhou sinalização nova recebe `reevaluate` com
   os identificadores das novas: ele volta para a fila como "reavaliar", só com elas
   para decidir.

O resumo, os estados e o veredito são recalculados depois da mescla. Ler, mesclar e
gravar acontecem com o banco seguro, sem outra requisição no meio.

## Programa fechado no meio da análise

Ao abrir, o lote que ficou `queued` ou `processing` volta para a fila, do mais antigo ao
mais novo ([ADR-0036](../adr/0036-retomada-e-falha-isolada-por-pagina.md)):

- a análise é refeita do começo, com o mesmo identificador, o perfil gravado com o lote e a
  estação de quando ele foi aberto;
- a conferência continua sobre o que já estava liberado. Um relatório parcial só é gravado
  quando já contém todos os processos do relatório que está no banco;
- a passada final faz a mescla acima: as decisões ficam;
- o retrato da pasta é o de antes: arquivo trocado enquanto o programa estava fechado
  continua barrando o salvamento;
- a trava da caixa não é pedida de novo. Se outra máquina a assumiu, continua com ela.

O lote vira `failed`, com o motivo, e solta a trava se: a pasta não responde em um minuto
(a rede pode demorar depois de ligar o computador), falta arquivo que estava nela ou o
perfil gravado com o lote sumiu. Com os modelos do programa danificados, nada é retomado: o
lote espera a próxima abertura.
