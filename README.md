# 💼 RendaPerene

Aplicativo para acompanhar investimentos brasileiros (B3) e planejar a aposentadoria.
Reúne a carteira, os proventos e as metas de investimento para ajudar a acompanhar
o patrimônio e estimar os aportes necessários para a renda futura desejada.

A interface é em português e abre no navegador do próprio computador. As carteiras
ficam em bancos SQLite locais, sem conta obrigatória ou telemetria. O backup no
Google Drive é opcional.

## Funcionalidades

- **Carteira:** posições, preço médio, indicadores de desempenho e histórico de movimentações.
- **Operações:** lançamentos manuais, edição de registros e importação de planilhas da B3.
  Movimentos de direitos de subscrição não geram posições ou custos pendentes;
  subscrições efetivadas são importadas como compras.
  Entradas sem custo podem ser regularizadas ou ignoradas pelo botão vermelho **Ignorar**,
  com confirmação antes de desconsiderar a entrada na carteira.
- **Proventos:** acompanhamento de dividendos, JCP e rendimentos, com sugestões do Yahoo Finance.
- **Análise de ativos:** cotações, históricos, indicadores e avaliação pelo método de Bazin.
- **Planejamento:** simulações de aposentadoria, projeções de aportes e metas por ativo.
- **Dados e backups:** múltiplas carteiras locais, backup protegido por senha e integração opcional com o Google Drive.

## Instalar o aplicativo

Baixe o instalador para **Windows 10 ou posterior (64 bits)** ou **Ubuntu (64 bits)** nas
[releases](https://github.com/R-Mascarenhas/RendaPerene/releases/latest).
As distribuições incluem o ambiente necessário, sem exigir instalação separada de Python.

Consulte o [guia de instalação e atualização](docs/user-guide.md#instalação-e-atualizações)
para os procedimentos de cada sistema. As consultas de mercado e o backup no Drive
precisam de internet; seus registros continuam locais.

## Executar pelo código-fonte

Requer **Python 3.10 a 3.14**. Os comandos de instalação e execução para Linux e
Windows estão no [guia de desenvolvimento](docs/development.md#executar-pelo-código-fonte).

## Documentação

- [Guia de uso, dados e backups](docs/user-guide.md).
- [Backup opcional no Google Drive](docs/google-drive-setup.md).
- [Desenvolvimento e validação](docs/development.md) e [arquitetura](ARCHITECTURE.md).
- [Publicação de releases](docs/release.md).
- [Site público e configuração do GitHub Pages](docs/github-pages-setup.md).

## Licença

Distribuído sob a [GNU Affero General Public License v3.0](LICENSE).
