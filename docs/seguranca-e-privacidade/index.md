# Segurança e privacidade

## Dados que o sistema guarda

| O quê | Onde | Por quanto tempo |
| --- | --- | --- |
| Lote enviado pelo navegador | `QA_DATA_DIR/batches/<id>/input` | `QA_RETENTION_HOURS` (padrão 24 h); depois é apagado |
| Cópias corrigidas das páginas e log de correções | `QA_DATA_DIR/batches/<id>/corrected` | Junto com o lote |
| Relatório, sinalizações, decisões e histórico | `QA_DATA_DIR/qa.sqlite3` | Junto com o lote |
| Lote local (pasta lida no lugar) | Na pasta original | Nunca é copiado, alterado nem apagado; só o retrato e as cópias corrigidas ficam em `data_dir/batches/<id>` |
| Lote corrigido gravado em pasta | `output_dir` | Até alguém apagar |
| Cópias do banco local (decisões e auditoria, nenhuma imagem) | `backup_dir/<máquina>/<usuário>` (ou `data_dir/backups`) | As 14 mais recentes de cada máquina e usuário |
| Trava de caixa em conferência (caixa, conferente, máquina e horários; nenhum conteúdo de página) | `reports_dir/travas` (ou `data_dir/travas`) e histórico `historico.jsonl` | A trava, até a caixa ser concluída; o histórico, até a TI apagar |

O motor em nuvem só deve receber documentos sintéticos ou públicos
([princípio 1](../visao-geral/principios.md)); a tela de envio avisa isso. Documento de
cliente só é processado dentro da rede da empresa.

## Acesso

- Com `QA_API_TOKEN` definido, as rotas da API exigem `Authorization: Bearer <token>`.
  Sem ele, a API fica aberta: só para desenvolvimento local e para a demonstração com
  dados sintéticos (ADR-0010).
- **Programa desktop** (ADR-0011): o motor escuta só em `127.0.0.1`, numa porta escolhida
  pelo sistema; token novo a cada abertura, entregue à janela pela ponte (nunca na URL);
  só os cabeçalhos `Host` `127.0.0.1:<porta>` e `localhost:<porta>` passam (contra DNS
  rebinding); nenhum CORS. No plano B pelo navegador, o token é trocado por um código de
  uso único que vale 2 minutos.
- O log e o diagnóstico nunca gravam imagem nem texto de página, e mascaram caminhos
  absolutos.
- **Token de administrador** (ADR-0016): gerado por `qa admin token`, mostrado uma vez;
  só o hash scrypt fica no arquivo da máquina. Cinco erros bloqueiam por um minuto. Sem
  hash, a área de administração não existe.
- `GET /health` e a interface servida na mesma origem são públicos e não expõem dado de
  lote.
- O CORS só aceita as origens listadas em `QA_CORS_ORIGINS`; servindo a interface na
  mesma origem, nenhuma origem é liberada.
- Envios são limitados por `QA_MAX_UPLOAD_MB`, e nomes de arquivo com `..` ou caminho
  absoluto são recusados.

## O original nunca é alterado

O motor só lê o lote. Correções são gravadas em cópias, e o lote corrigido é um arquivo
novo com manifesto e SHA-256 de cada página de origem e de destino
([correções](../especificacoes/corrections.md)).

## Dependências

Política e lista em [Licenças de terceiros](licencas.md).

Avisos abertos nas versões travadas em `engine/uv.lock` (conferidos com `pip-audit` em
2026-12-24):

| Pacote | Aviso | Situação |
| --- | --- | --- |
| Pillow 13.0.0 | [GHSA-rr9w-vmjp-9cg9](https://github.com/python-pillow/Pillow/security/advisories/GHSA-rr9w-vmjp-9cg9) (CVE-2026-137940): divisão ou resto em `ImageMath` derruba o processo com uma imagem preparada | Sem versão corrigida publicada. **Não afeta o programa:** o motor, as ferramentas e o empacotamento não usam `ImageMath`; `tests/test_architecture.py` impede que passem a usar. Atualizar o Pillow quando sair a correção |
