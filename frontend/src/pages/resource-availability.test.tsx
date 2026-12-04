import { screen,waitFor,render } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe,it,expect } from 'vitest';
import { mockHttp,json,failure,resource,user } from '../test/http';
import type { Handler } from '../test/http';
import { renderApp } from '../test/renderApp';
import { MemoryRouter } from 'react-router';
import { SessionProvider } from '../auth/SessionProvider';
import { ResourceAvailabilitySection } from '../components/ResourceAvailabilitySection';

const check={id:'d75fc632-e507-4cfa-9ca3-0fc9d9b48c05',resource_id:resource.id,identifier_id:'a75fc632-e507-4cfa-9ca3-0fc9d9b48c05',namespace:'lab',ipv4:'10.42.0.9',port:22,
  interval_seconds:60,timeout_ms:3000,row_version:1,revision:1,enabled:false,operational_condition:'disabled',confirmed_state:'unknown',freshness:'never_observed',last_observation_at:null,last_result:null};
const identifier={id:check.identifier_id,resource_id:resource.id,identifier_value:check.ipv4,normalized_value:check.ipv4,namespace:'lab',source_type:'manual',source_instance:user.id,state:'active',valid_from:'2026-11-18T10:00:00Z',valid_until:null};
const editor=['inventory_editor','monitoring_reader','monitoring_editor'];
const page=(items:unknown[]=[])=>({items,total:items.length,page:1,per_page:20});
function http(handler:Handler,roles=editor){return mockHttp((url,options)=>{
  if(url.pathname.endsWith('/auth/me'))return json({user:{...user,roles}});
  if(url.pathname.endsWith('/auth/csrf'))return json({csrf_token:'monitoring-csrf'});
  if(url.pathname.endsWith('/inventory/resources/'+resource.id))return json(resource);
  if(url.pathname.endsWith('/identifiers'))return json({...page([identifier]),resource_row_version:1});
  if(url.pathname.endsWith('/history'))return json({resource_id:resource.id,...page()});
  return handler(url,options);
});}
async function fill(){await userEvent.click(await screen.findByRole('button',{name:'Consultar associações IPv4'}));await screen.findByRole('option',{name:'10.42.0.9 · lab'});await userEvent.selectOptions(screen.getByLabelText('Associação IPv4'),check.identifier_id);}

describe('Disponibilidade Inventory',()=>{
  it('cria desabilitado com CSRF, chave UUID e sem probe',async()=>{
    const writes:RequestInit[]=[];
    const mock=http((_url,options)=>{
      if(options.method==='POST'){writes.push(options);expect(options.headers).toMatchObject({'X-CSRF-Token':'monitoring-csrf','Idempotency-Key':expect.stringMatching(/^[0-9a-f-]{36}$/)});expect(JSON.parse(String(options.body))).toEqual({identifier_id:check.identifier_id,namespace:'lab',port:22,interval_seconds:60,timeout_ms:3000});return json({id:check.id,row_version:1,revision:1,enabled:false},201);}
      return json(page(writes.length?[check]:[]));
    });
    renderApp('/inventory/'+resource.id);await fill();await userEvent.click(screen.getByRole('button',{name:'Criar check desabilitado'}));
    expect(await screen.findByText(/Estado confirmado: UNKNOWN/)).toBeInTheDocument();expect(writes).toHaveLength(1);
    expect(mock.mock.calls.some(c=>String(c[0]).includes('/probe'))).toBe(false);
    expect(screen.queryByRole('button',{name:/^Habilitar /})).not.toBeInTheDocument();
  });
  it('autoriza IP e porta, cria desabilitado e só habilita com ação explícita', async () => {
    const writes: string[] = [];
    let authorized = false;
    let current: typeof check | undefined;
    http((url, options) => {
      if (url.pathname.endsWith('/target-authorization')) {
        const state = { ipv4: check.ipv4, port: check.port };
        if (options.method === 'POST') {
          writes.push('authorize');
          expect(options.headers).toMatchObject({ 'X-CSRF-Token': 'monitoring-csrf' });
          expect(JSON.parse(String(options.body))).toEqual({ identifier_id: identifier.id, port: check.port });
          authorized = true;
        }
        return json({ ...state, state: authorized ? 'authorized' : 'authorization_required' });
      }
      if (options.method === 'POST' && url.pathname.endsWith('/checks')) {
        expect(authorized).toBe(true);
        writes.push('create');
        current = check;
        return json(check, 201);
      }
      if (options.method === 'POST' && url.pathname.endsWith('/enable')) {
        expect(current?.enabled).toBe(false);
        writes.push('enable');
        current = { ...check, enabled: true, row_version: 2, operational_condition: 'ready' };
        return json(current);
      }
      return json(page(current ? [current] : []));
    }, [...editor, 'monitoring_operator']);
    renderApp('/inventory/' + resource.id);
    await fill();
    expect(await screen.findByText('10.42.0.9:22')).toBeVisible();
    await userEvent.click(await screen.findByRole('button', { name: 'Autorizar 10.42.0.9:22' }));
    expect(await screen.findByText(/Destino autorizado/)).toBeVisible();
    expect(writes).toEqual(['authorize']);
    await userEvent.click(screen.getByRole('button', { name: 'Criar check desabilitado' }));
    const enable = await screen.findByRole('button', { name: 'Habilitar 10.42.0.9:22' });
    expect(writes).toEqual(['authorize', 'create']);
    await userEvent.click(enable);
    await screen.findByRole('button', { name: 'Desabilitar 10.42.0.9:22' });
    expect(writes).toEqual(['authorize', 'create', 'enable']);
  });

  it.each(['authorization_required', 'outside_scope'])('explica %s sem oferecer autorização a um editor', async state => {
    http(url => url.pathname.endsWith('/target-authorization')
      ? json({ state, port: 22 }) : json(page()));
    renderApp('/inventory/' + resource.id);
    await fill();
    expect(await screen.findByText(state === 'authorization_required' ? /Peça a um operador/ : /fora do âmbito de rede/))
      .toBeVisible();
    expect(screen.queryByRole('button', { name: /^Autorizar/ })).not.toBeInTheDocument();
  });

  it.each(['inventory_editor','monitoring_editor','monitoring_operator'])('não assume leitura a partir de %s',async role=>{
    let reads=0;http(()=>{reads++;return json(page());},[role]);renderApp('/inventory/'+resource.id);
    await screen.findByRole('heading',{name:resource.display_name});expect(screen.queryByRole('heading',{name:'Disponibilidade'})).not.toBeInTheDocument();expect(reads).toBe(0);
  });
  it('reader consulta sem comandos e operator habilita com versão sem formulário',async()=>{
    let writes=0;http((_url,options)=>{
      if(options.method==='POST'){writes++;expect(options.headers).toMatchObject({'If-Match':'"mon-check:'+check.id+':1"'});expect(JSON.parse(String(options.body))).toEqual({});return json({...check,enabled:true,row_version:2});}
      return json(page([check]));
    },['inventory_editor','monitoring_reader','monitoring_operator']);
    renderApp('/inventory/'+resource.id);await userEvent.click(await screen.findByRole('button',{name:'Habilitar 10.42.0.9:22'}));await waitFor(()=>expect(writes).toBe(1));
    expect(screen.queryByLabelText('Porta TCP')).not.toBeInTheDocument();
  });
  it('permite a um operador autorizar sem conceder criação de checks', async () => {
    http(url => url.pathname.endsWith('/target-authorization')
      ? json({ state: 'authorization_required', port: 22 }) : json(page()),
    ['inventory_editor', 'monitoring_reader', 'monitoring_operator']);
    renderApp('/inventory/' + resource.id);
    await userEvent.click(await screen.findByRole('button', { name: 'Autorizar um destino TCP' }));
    await screen.findByRole('option', { name: '10.42.0.9 · lab' });
    await userEvent.selectOptions(screen.getByLabelText('Associação IPv4'), identifier.id);
    expect(await screen.findByRole('button', { name: 'Autorizar 10.42.0.9:22' })).toBeVisible();
    expect(screen.queryByRole('button', { name: 'Criar check desabilitado' })).not.toBeInTheDocument();
  });

  it('reader não tem edição nem habilitação',async()=>{
    http(()=>json(page([check])),['inventory_reader','monitoring_reader']);renderApp('/inventory/'+resource.id);
    await screen.findByRole('heading',{name:'Disponibilidade'});await screen.findByText(/Estado confirmado: UNKNOWN/);
    expect(screen.queryByRole('button',{name:/^Habilitar /})).not.toBeInTheDocument();expect(screen.queryByLabelText('Porta TCP')).not.toBeInTheDocument();
  });
  it.each([
    ['unknown','never_observed','ready','UNKNOWN'],['up','fresh','ready','UP'],['down','fresh','ready','DOWN'],
    ['up','stale','ready','STALE'],['up','fresh','disabled','Desabilitado'],['up','fresh','blocked_resource','Bloqueado']
  ])('distingue estado %s / %s / %s',async(state,freshness,operational,effective)=>{
    http(()=>json(page([{...check,confirmed_state:state,freshness,operational_condition:operational,enabled:operational!=='disabled'}])),['inventory_reader','monitoring_reader']);
    renderApp('/inventory/'+resource.id);expect(await screen.findByText(new RegExp('Estado efetivo: '+effective))).toBeInTheDocument();
  });
  it.each([['up', 'Disponível'], ['down', 'Indisponível']])('mostra o círculo %s na ficha', async (state, label) => {
    http(() => json(page([{ ...check, enabled: true, operational_condition: 'ready',
      effective_state: state, confirmed_state: state, freshness: 'fresh',
      last_result: { completed_at: '2026-12-03T17:42:00Z' } }])), ['inventory_reader', 'monitoring_reader']);
    renderApp('/inventory/' + resource.id);
    expect(await screen.findByText(label)).toHaveAttribute('data-tone', state);
  });

  it('mostra o círculo cinzento na ficha sem checks', async () => {
    http(() => json(page()), ['inventory_reader', 'monitoring_reader']);
    renderApp('/inventory/' + resource.id);
    expect(await screen.findByText('Sem checks configurados.')).toHaveAttribute('data-tone', 'neutral');
  });

  it.each(['timeout','503'])('preserva rascunho após %s e consulta sem repetir POST',async kind=>{
    let writes=0;http((_url,options)=>{
      if(options.method==='POST'){writes++;if(kind==='timeout')throw new TypeError('simulated timeout');return failure(503,'monitoring_unavailable');}
      return json(page());
    });renderApp('/inventory/'+resource.id);await fill();await userEvent.clear(screen.getByLabelText('Porta TCP'));await userEvent.type(screen.getByLabelText('Porta TCP'),'443');
    await userEvent.click(screen.getByRole('button',{name:'Criar check desabilitado'}));
    await userEvent.click(await screen.findByRole('button',{name:'Consultar disponibilidade atual'}));
    await waitFor(()=>expect(screen.getByRole('button',{name:'Criar check desabilitado'})).toBeEnabled());
    expect(screen.getByLabelText('Porta TCP')).toHaveValue(443);expect(screen.getByLabelText('Associação IPv4')).toHaveValue(check.identifier_id);expect(writes).toBe(1);
  });
  it('edição usa PATCH e versão atual sem habilitação implícita',async()=>{
    let writes=0;http((_url,options)=>{if(options.method==='PATCH'){writes++;expect(options.headers).toMatchObject({'If-Match':'"mon-check:'+check.id+':1"'});expect(JSON.parse(String(options.body))).not.toHaveProperty('enabled');return json({...check,row_version:2});}return json(page([check]));});
    renderApp('/inventory/'+resource.id);await userEvent.click(await screen.findByRole('button',{name:'Editar 10.42.0.9:22'}));await userEvent.click(screen.getByRole('button',{name:'Guardar configuração'}));await waitFor(()=>expect(writes).toBe(1));
  });
  it('histórico apresenta resultados e transições sem operações de rede',async()=>{
    http(url=>{
      if(url.pathname.endsWith('/results'))return json(page([{id:'result',check_id:check.id,technical_code:'refused',completed_at:'2026-11-19T00:00:00Z'}]));
      if(url.pathname.endsWith('/transitions'))return json(page([{id:'transition',check_id:check.id,before_state:'unknown',after_state:'down',occurred_at:'2026-11-19T00:00:00Z'}]));
      return json(page([check]));
    });renderApp('/inventory/'+resource.id);await userEvent.click(await screen.findByRole('button',{name:'Histórico 10.42.0.9:22'}));expect(await screen.findByText(/Ligação recusada/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button',{name:'Transições'}));expect(await screen.findByText(/UNKNOWN → DOWN/)).toBeInTheDocument();
  });
  it('mudar recurso elimina o rascunho anterior',async()=>{
    http(_url=>json(page([])));const other='272b1a76-a172-4314-a4fe-eef7b706bff3';
    const view=(rid:string)=><MemoryRouter><SessionProvider><ResourceAvailabilitySection resourceId={rid} archived={false}/></SessionProvider></MemoryRouter>;
    const rendered=render(view(resource.id));await fill();await userEvent.clear(screen.getByLabelText('Porta TCP'));await userEvent.type(screen.getByLabelText('Porta TCP'),'443');
    rendered.rerender(view(other));await waitFor(()=>expect(screen.getByLabelText('Porta TCP')).toHaveValue(22));expect(screen.getByLabelText('Associação IPv4')).toHaveValue('');
  });
});

describe('MON-FUNC-01 — estado do serviço',()=>{
  const service={state:'inactive',network_paused:false,observed_at:'2026-11-20T15:00:00Z'};
  it('mostra Monitoring inativo mesmo sem checks e atualiza apenas por GET',async()=>{
    const requests:RequestInit[]=[];
    http((_url,options)=>{requests.push(options);return json({...page(),service});},['inventory_reader','monitoring_reader']);
    renderApp('/inventory/'+resource.id);
    expect(await screen.findByText(/Serviço Monitoring globalmente inativo/)).toBeInTheDocument();
    expect(screen.getByText('Sem checks configurados.')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button',{name:'Atualizar disponibilidade'}));
    await waitFor(()=>expect(requests.length).toBe(2));
    expect(requests.every(r=>!r.method||r.method==='GET')).toBe(true);
  });
  it('check enabled não implica serviço ativo nem cria uma execução',async()=>{
    let writes=0;
    http((_url,options)=>{
      if(options.method==='POST'){writes++;return json({...check,enabled:true,row_version:2});}
      return json({...page([{...check,enabled:writes>0,operational_condition:writes?'blocked_controller':'disabled'}]),service});
    },['inventory_editor','monitoring_reader','monitoring_operator']);
    renderApp('/inventory/'+resource.id);
    await userEvent.click(await screen.findByRole('button',{name:'Habilitar 10.42.0.9:22'}));
    expect(await screen.findByRole('button',{name:'Desabilitar 10.42.0.9:22'})).toBeInTheDocument();
    expect(screen.getByText(/Serviço Monitoring globalmente inativo/)).toBeInTheDocument();
    expect(writes).toBe(1);
  });
  it('distingue presença de líder de READY e mostra pausa de rede',async()=>{
    http(()=>json({...page([check]),service:{...service,state:'leader_present',network_paused:true}}),['inventory_reader','monitoring_reader']);
    renderApp('/inventory/'+resource.id);
    expect(await screen.findByText(/Liderança Monitoring observada/)).toBeInTheDocument();
    expect(screen.getByText(/Operações de rede pausadas/)).toBeInTheDocument();
    expect(screen.queryByText(/Serviço Monitoring globalmente inativo/)).not.toBeInTheDocument();
  });
  it('API anterior sem observabilidade não prova serviço ativo ou inativo',async()=>{
    http(()=>json(page([check])),['inventory_reader','monitoring_reader']);
    renderApp('/inventory/'+resource.id);
    expect(await screen.findByText(/Estado global do serviço Monitoring desconhecido/)).toBeInTheDocument();
  });
  it('resposta de serviço inválida falha sem apresentar disponibilidade inventada',async()=>{
    http(()=>json({...page([check]),service:{...service,state:'READY'}}),['inventory_reader','monitoring_reader']);
    renderApp('/inventory/'+resource.id);
    expect(await screen.findByRole('button',{name:'Tentar novamente'})).toBeInTheDocument();
    expect(screen.queryByText(/Liderança Monitoring observada/)).not.toBeInTheDocument();
  });
  it('mostra última verificação técnica separada da última observação válida',async()=>{
    http(()=>json({...page([{...check,last_result:{technical_code:'local_error',completed_at:'2026-11-20T14:00:00Z'},last_observation_at:null}]),service}),['inventory_reader','monitoring_reader']);
    renderApp('/inventory/'+resource.id);
    expect(await screen.findByText(/Última verificação:.*20/)).toHaveTextContent('Última observação válida: Não disponível');
    expect(screen.getByText(/Última causa: Erro local/)).toBeInTheDocument();
  });
});
