-- Retomar a análise ao abrir (ADR-0036): a estação escolhida ao abrir o lote fica gravada,
-- para a análise refeita usar os mesmos ajustes. Os números 0015 a 0017 existem na versão
-- web e ficam reservados.
ALTER TABLE batches ADD COLUMN station_id TEXT;
