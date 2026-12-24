### Fixed

- A CI lab grade closes when GitHub answers its finished check as invalid. The grade keeps its verdict and stores the refusal text beside it, where `GET /grades/<sha>` shows both under `refused_checks`, and that check is sent no more. Before, the grade stayed live, was read again every minute and never kept its verdict. A server error or a rate limit is still tried again after each hold.
