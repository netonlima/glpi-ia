<?php

// Copie para config.php (na mesma pasta) e preencha. Este arquivo não é servido pelo GLPI.
return [
    // endereço da página da IA, visto a partir do servidor do GLPI (porta de [servidor] no config.ini da IA)
    'url'   => 'http://IP-DA-IA:8090',
    // a mesma chave de [plugin_glpi] chave no config.ini da máquina da IA
    'chave' => 'COLE-AQUI-A-CHAVE',
    // Quem pode usar (login do GLPI, o usuário com que a pessoa entra). Fase de testes: liste só os
    // logins liberados, entre aspas e separados por vírgula, ex.: ['seu.login', 'colega.ti'].
    // Vazio, [], = todos os técnicos.
    'usuarios' => [],
    // Lembrete ao gravar uma solução curta demais ("resolvido", "ok", "feito"): só avisa, o técnico pode
    // gravar assim mesmo. false = desligado. Soluções com menos caracteres que o mínimo também avisam.
    'lembrete_solucao'           => true,
    'lembrete_minimo_caracteres' => 20,
];
