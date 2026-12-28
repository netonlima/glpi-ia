<?php

/**
 * Ponte entre o navegador do técnico e a máquina da IA (rede interna).
 *
 * Ações (POST, JSON, com o token CSRF do GLPI no cabeçalho):
 *   estado         -> {"ativo": true|false, "lembrete_solucao", "lembrete_minimo"}  (o botão só aparece para
 *                     técnicos, com o plugin configurado)
 *   conversar      -> chat; com "chamado", a IA usa o chamado aberto como contexto (resposta em partes)
 *   sugestao       -> sugestão de solução para o chamado (resposta em partes)
 *   avaliar        -> 👍/👎 e correção
 *   acompanhamento -> grava o texto revisado como acompanhamento PRIVADO, em nome do técnico logado
 *   categoria      -> sugestão de categoria e tipo (incidente/requisição) para o chamado
 *   aplicar_categoria -> aplica a categoria e o tipo escolhidos, com as permissões do técnico logado
 *
 * Só técnicos (interface padrão) usam; o acesso ao chamado é conferido pelas permissões do GLPI.
 */

use Glpi\Exception\Http\AccessDeniedHttpException;
use Glpi\Exception\Http\BadRequestHttpException;
use Symfony\Component\HttpFoundation\JsonResponse;
use Symfony\Component\HttpFoundation\StreamedResponse;

$acao = $_GET['acao'] ?? '';
$tecnico = Session::getLoginUserID() && Session::getCurrentInterface() === 'central';
$cfg = plugin_assistenteia_config();

// fase de testes: com 'usuarios' preenchido no config.php, só esses logins usam o plugin
$liberados = array_values(array_filter(array_map(
    static fn ($login) => mb_strtolower(trim((string) $login)),
    (array) ($cfg['usuarios'] ?? [])
)));
$login = mb_strtolower((string) ($_SESSION['glpiname'] ?? ''));
$liberado = $tecnico && ($liberados === [] || in_array($login, $liberados, true));

if ($acao === 'estado') {
    return new JsonResponse([
        'ativo'            => $liberado && $cfg !== null,
        // lembrete de solução bem escrita (config.php; ligado se não estiver lá)
        'lembrete_solucao' => (bool) ($cfg['lembrete_solucao'] ?? true),
        'lembrete_minimo'  => max(0, (int) ($cfg['lembrete_minimo_caracteres'] ?? 20)),
    ]);
}
if (!$liberado) {
    throw new AccessDeniedHttpException();
}
if ($cfg === null) {
    return new JsonResponse(['erro' => 'Plugin Assistente IA sem config.php'], 503);
}

$dados = json_decode(file_get_contents('php://input') ?: '{}', true);
if (!is_array($dados)) {
    throw new BadRequestHttpException();
}

/** Confere no GLPI se o técnico logado pode ver o chamado. Devolve o id ou null. */
$chamadoPermitido = static function ($valor): ?int {
    $id = (int) $valor;
    if ($id <= 0) {
        return null;
    }
    $ticket = new Ticket();
    if (!$ticket->can($id, READ)) {
        throw new AccessDeniedHttpException();
    }
    return $id;
};

$cabecalhos = [
    'Content-Type: application/json',
    'X-IA-Chave: ' . $cfg['chave'],
    'X-IA-Usuario: ' . ($_SESSION['glpiname'] ?? ''),
];

/** Repassa para a IA e devolve a resposta aos pedaços (a IA escreve enquanto pensa). */
$repassarEmPartes = static function (string $caminho, array $corpo) use ($cfg, $cabecalhos): StreamedResponse {
    // libera a sessão: senão as outras abas do GLPI do técnico ficam travadas até a IA terminar
    session_write_close();
    return new StreamedResponse(static function () use ($cfg, $cabecalhos, $caminho, $corpo) {
        @set_time_limit(330);
        while (ob_get_level() > 0) {
            ob_end_flush();
        }
        $ch = curl_init($cfg['url'] . $caminho);
        curl_setopt_array($ch, [
            CURLOPT_POST           => true,
            CURLOPT_POSTFIELDS     => json_encode($corpo, JSON_UNESCAPED_UNICODE),
            CURLOPT_HTTPHEADER     => $cabecalhos,
            CURLOPT_CONNECTTIMEOUT => 5,
            CURLOPT_TIMEOUT        => 320,
            CURLOPT_WRITEFUNCTION  => static function ($ch, $pedaco) {
                echo $pedaco;
                flush();
                return strlen($pedaco);
            },
        ]);
        if (curl_exec($ch) === false) {
            echo json_encode(['erro' => 'A IA não está acessível a partir do GLPI: ' . curl_error($ch)],
                JSON_UNESCAPED_UNICODE) . "\n";
        }
        curl_close($ch);
    }, 200, [
        'Content-Type'      => 'text/plain; charset=utf-8',
        'Cache-Control'     => 'no-cache',
        'X-Accel-Buffering' => 'no',
    ]);
};

/** Repassa e devolve o JSON da IA com o mesmo código de status. */
$repassarJson = static function (string $caminho, array $corpo) use ($cfg, $cabecalhos): JsonResponse {
    $ch = curl_init($cfg['url'] . $caminho);
    curl_setopt_array($ch, [
        CURLOPT_POST           => true,
        CURLOPT_POSTFIELDS     => json_encode($corpo, JSON_UNESCAPED_UNICODE),
        CURLOPT_HTTPHEADER     => $cabecalhos,
        CURLOPT_RETURNTRANSFER => true,
        CURLOPT_CONNECTTIMEOUT => 5,
        CURLOPT_TIMEOUT        => 30,
    ]);
    $saida = curl_exec($ch);
    $status = (int) curl_getinfo($ch, CURLINFO_RESPONSE_CODE);
    $erro = curl_error($ch);
    curl_close($ch);
    if ($saida === false) {
        return new JsonResponse(['erro' => 'A IA não está acessível a partir do GLPI: ' . $erro], 502);
    }
    return new JsonResponse(json_decode($saida, true) ?? ['erro' => 'Resposta inválida da IA'], $status ?: 502);
};

switch ($acao) {
    case 'conversar':
        $mensagens = is_array($dados['mensagens'] ?? null) ? $dados['mensagens'] : [];
        $corpo = ['mensagens' => $mensagens];
        $chamado = $chamadoPermitido($dados['chamado'] ?? 0);
        if ($chamado !== null) {
            $corpo['chamado'] = $chamado;
        }
        return $repassarEmPartes('/api/conversar', $corpo);

    case 'sugestao':
        $chamado = $chamadoPermitido($dados['chamado'] ?? 0);
        if ($chamado === null) {
            throw new BadRequestHttpException();
        }
        return $repassarEmPartes('/api/sugestao', ['chamado' => $chamado]);

    case 'avaliar':
        $corpo = array_intersect_key($dados, array_flip(['id', 'nota', 'correcao', 'mensagens', 'fontes', 'modo']));
        return $repassarJson('/api/avaliar', $corpo);

    case 'acompanhamento':
        $chamado = $chamadoPermitido($dados['chamado'] ?? 0);
        $texto = trim((string) ($dados['texto'] ?? ''));
        if ($chamado === null || $texto === '') {
            return new JsonResponse(['erro' => 'Escreva o texto do acompanhamento'], 400);
        }
        $texto = mb_substr($texto, 0, 20000);
        $html = '<p><strong>💡 Sugestão da IA</strong> (revisada pelo técnico)</p><p>'
            . nl2br(htmlspecialchars($texto, ENT_QUOTES | ENT_SUBSTITUTE, 'UTF-8')) . '</p>';
        $entrada = [
            'itemtype'   => 'Ticket',
            'items_id'   => $chamado,
            'content'    => $html,
            'is_private' => 1,
        ];
        $acompanhamento = new ITILFollowup();
        if (!$acompanhamento->can(-1, CREATE, $entrada)) {
            return new JsonResponse(['erro' => 'Você não pode adicionar acompanhamentos neste chamado'], 403);
        }
        $id = $acompanhamento->add($entrada);
        if (!$id) {
            return new JsonResponse(['erro' => 'O GLPI não aceitou o acompanhamento'], 500);
        }
        return new JsonResponse(['ok' => true, 'id' => $id]);

    case 'categoria':
        $chamado = $chamadoPermitido($dados['chamado'] ?? 0);
        if ($chamado === null) {
            throw new BadRequestHttpException();
        }
        $resposta = $repassarJson('/api/categoria', ['chamado' => $chamado]);
        // o botão "Aplicar" só aparece para quem pode alterar o chamado
        $conteudo = json_decode((string) $resposta->getContent(), true);
        if (is_array($conteudo) && !isset($conteudo['erro'])) {
            $conteudo['pode_aplicar'] = (new Ticket())->can($chamado, UPDATE);
            return new JsonResponse($conteudo, $resposta->getStatusCode());
        }
        return $resposta;

    case 'aplicar_categoria':
        $chamado = $chamadoPermitido($dados['chamado'] ?? 0);
        $categoriaId = (int) ($dados['categoria'] ?? 0);
        $tipo = (int) ($dados['tipo'] ?? 0);
        if ($chamado === null || $categoriaId <= 0 || !in_array($tipo, [Ticket::INCIDENT_TYPE, Ticket::DEMAND_TYPE], true)) {
            return new JsonResponse(['erro' => 'Categoria ou tipo inválido'], 400);
        }
        $ticket = new Ticket();
        if (!$ticket->getFromDB($chamado) || !$ticket->can($chamado, UPDATE)) {
            return new JsonResponse(['erro' => 'Você não pode alterar este chamado'], 403);
        }
        $categoria = new ITILCategory();
        if (!$categoria->getFromDB($categoriaId)) {
            return new JsonResponse(['erro' => 'Categoria não encontrada'], 404);
        }
        $campo = $tipo === Ticket::INCIDENT_TYPE ? 'is_incident' : 'is_request';
        if (empty($categoria->fields[$campo])) {
            return new JsonResponse(['erro' => 'Esta categoria não vale para o tipo escolhido'], 400);
        }
        // a categoria precisa estar disponível na entidade do chamado (a mesma, ou uma acima com "recursiva")
        $entidade = (int) $ticket->fields['entities_id'];
        $entidadeCategoria = (int) $categoria->fields['entities_id'];
        $acima = $entidadeCategoria !== $entidade
            && !empty($categoria->fields['is_recursive'])
            && in_array($entidadeCategoria, array_map('intval', (new DbUtils())->getAncestorsOf('glpi_entities', $entidade)), true);
        if ($entidadeCategoria !== $entidade && !$acima) {
            return new JsonResponse(['erro' => 'Esta categoria não está disponível na entidade do chamado'], 400);
        }
        if (!$ticket->update(['id' => $chamado, 'itilcategories_id' => $categoriaId, 'type' => $tipo])) {
            return new JsonResponse(['erro' => 'O GLPI não aceitou a alteração'], 500);
        }
        return new JsonResponse(['ok' => true]);
}

throw new BadRequestHttpException();
