<?php

/**
 * Assistente IA – botão de chat e sugestão de solução nos chamados, usando a IA local (GLPI IA).
 * O navegador só fala com o próprio GLPI; o plugin confere o login e repassa para a máquina da IA.
 */

use Glpi\Plugin\Hooks;

define('PLUGIN_ASSISTENTEIA_VERSION', '1.0.0');

function plugin_version_assistenteia()
{
    return [
        'name'           => 'Assistente IA',
        'version'        => PLUGIN_ASSISTENTEIA_VERSION,
        'author'         => 'Valtencir Neto',
        'license'        => 'GPLv3',
        'homepage'       => '',
        'requirements'   => [
            'glpi' => ['min' => '11.0.0', 'max' => '11.0.99'],
            'php'  => ['min' => '8.2'],
        ],
        // o JS do plugin não usa scripts inline: o GLPI pode manter a política de segurança (CSP) ligada
        'csp_compliant'  => true,
    ];
}

function plugin_init_assistenteia()
{
    global $PLUGIN_HOOKS;

    // arquivos em public/: public/assistenteia.js e public/assistenteia.css
    $PLUGIN_HOOKS[Hooks::ADD_JAVASCRIPT]['assistenteia'] = 'assistenteia.js';
    $PLUGIN_HOOKS[Hooks::ADD_CSS]['assistenteia']        = 'assistenteia.css';
}

/** Lê config.php (endereço da IA e chave combinada). Devolve null se não estiver configurado. */
function plugin_assistenteia_config(): ?array
{
    $arquivo = __DIR__ . '/config.php';
    if (!is_readable($arquivo)) {
        return null;
    }
    // descarta qualquer saída do config.php (ex.: linha em branco antes da abertura ou depois do
    // fechamento do PHP), que estragaria as respostas do plugin.
    // Atenção: nunca escrever a marca de fechamento do PHP num comentário com //, ela encerra o código.
    ob_start();
    $cfg = include $arquivo;
    ob_end_clean();
    if (!is_array($cfg) || empty($cfg['url']) || empty($cfg['chave'])) {
        return null;
    }
    $cfg['url'] = rtrim($cfg['url'], '/');
    return $cfg;
}

function plugin_assistenteia_check_prerequisites()
{
    if (!function_exists('curl_init')) {
        echo 'O PHP precisa da extensão curl.';
        return false;
    }
    return true;
}

function plugin_assistenteia_check_config($verbose = false)
{
    if (plugin_assistenteia_config() !== null) {
        return true;
    }
    if ($verbose) {
        echo 'Copie config.exemplo.php para config.php e preencha url e chave.';
    }
    return false;
}
