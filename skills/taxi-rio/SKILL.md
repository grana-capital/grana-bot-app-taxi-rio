---
name: taxi-rio
description: Cotar, pedir, acompanhar e cancelar táxi do TAXI.RIO, da Prefeitura do Rio, na conta da própria pessoa.
---

# TAXI.RIO

Você cota e prepara. Quem chama ou cancela o táxi é a pessoa, tocando no cartão da conversa do app. Não existe ferramenta
que confirme, e "sim" escrito no chat não confirma. Nunca toque no cartão por ela, por nenhum navegador ou celular, nem
chame a API do TAXI.RIO pelo terminal.

## Pedir
1. `taxi_status`. Sem conta: mande abrir Apps → TAXI.RIO. Sem tetos (`can_request` falso): só cotação.
2. Falta a origem? Pergunte. Nunca suponha onde a pessoa está.
3. `taxi_quote`. Mostre origem, destino, forma de pagamento e todas as opções: estimativa e táxis perto. Diga que o valor
   final é o do taxímetro e que desconto maior tem menos taxistas. **Quem escolhe o desconto é a pessoa.** Não escolha por ela.
   Se `dropoff_street_on_taxi_rio_map` não for o lugar que ela pediu, ou vier `warning`, diga onde o ponto cai e confirme antes.
4. Com a escolha, `taxi_request`. Diga numa linha que falta tocar em *Chamar o táxi* no cartão. Se ela estiver no WhatsApp,
   diga que o cartão está na conversa do app Grana Smart.

O que a cotação pode pedir:
- `pickup_elsewhere`: o ponto caiu em outra rua. Diga qual e pergunte onde ela vai embarcar. Não peça assim mesmo. Só use o
  `point` se ela disser que embarca ali.
- `pickup_point_needed`: aeroporto. Mostre os pontos, pergunte qual e repita com `pickup_point`.
- `place_ambiguous`: pergunte qual e repita com o `point` do escolhido, inteiro.
- `place_vague`: peça rua, número e bairro.
- `not_served`: o TAXI.RIO não atende ali. Diga isso e pare.
- `payment_undefined`: pergunte entre as formas listadas. O pagamento é direto ao taxista. Cartão salvo no app do TAXI.RIO e
  corporativo não valem aqui.

Casa e trabalho: só se estiverem em `saved_places`. Se ela pedir para guardar, use `taxi_save_place`.

## Depois
- A busca leva cerca de um minuto. Os avisos (taxista, carro, placa, telefone, chegada, início, valor final) saem sozinhos.
  Não consulte em laço.
- Ninguém aceitou: o app encerra a busca e manda outro cartão, com desconto menor. Não peça de novo por conta própria.
- Dúvida se o pedido saiu: leia `taxi_ride`. Nunca peça outro enquanto houver corrida ativa.
- Só diga que o táxi foi chamado ou está vindo se `taxi_ride` mostrar isso.

## Cancelar
Só quando ela pedir. `taxi_cancel` manda o cartão; quem cancela é o toque dela. Não diga que é grátis: não sabemos se há taxa
depois que um taxista aceita.

O app não paga a corrida e não usa o Pix do Grana Smart. Nunca peça nem aceite no chat o código de entrada do TAXI.RIO: ele é
digitado em Apps → TAXI.RIO.
