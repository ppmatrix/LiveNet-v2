import { act,fireEvent,screen,waitFor,render,within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe,it,expect,vi } from 'vitest';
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
function http(handler:Handler,roles=editor,identifiers=[identifier],
  status=(url:URL)=>json({state:'authorization_required',port:Number(url.searchParams.get('port'))})){
  return mockHttp((url,options)=>{
    if(url.pathname.endsWith('/auth/me'))return json({user:{...user,roles}});
    if(url.pathname.endsWith('/auth/csrf'))return json({csrf_token:'monitoring-csrf'});
    if(url.pathname.endsWith('/inventory/resources/'+resource.id))return json(resource);
    if(url.pathname.endsWith('/networks')||url.pathname.endsWith('/hosts')||url.pathname.endsWith('/monitoring/resource-availability'))return json({items:[]});
  if(url.pathname.endsWith('/identifiers'))return json({...page(identifiers.map(i=>({...i,resource_id:url.pathname.split('/').at(-2)}))),resource_row_version:1});
    if(url.pathname.endsWith('/history'))return json({resource_id:resource.id,...page()});
    if(url.pathname.endsWith('/target-authorization')&&!options.method)return status(url);
    if(url.pathname.endsWith('/target-authorization')&&options.method==='GET')return status(url);
    return handler(url,options);
  });
}
async function openForm(){
  await userEvent.click(await screen.findByRole('button',{name:'Add TCP check'}));
  await screen.findByRole('option',{name:'10.42.0.9 · lab'});
}

describe('Disponibilidade Inventory',()=>{
  it('cria desabilitado com CSRF, chave UUID e sem probe',async()=>{
    const writes:RequestInit[]=[];
    const mock=http((_url,options)=>{
      if(options.method==='POST'){writes.push(options);expect(options.headers).toMatchObject({'X-CSRF-Token':'monitoring-csrf','Idempotency-Key':expect.stringMatching(/^[0-9a-f-]{36}$/)});expect(JSON.parse(String(options.body))).toEqual({identifier_id:check.identifier_id,namespace:'lab',port:22,interval_seconds:60,timeout_ms:3000,activate:false});return json(check,201);}
      return json(page(writes.length?[check]:[]));
    });
    renderApp('/inventory/'+resource.id);await openForm();await waitFor(()=>expect(screen.getByRole('button',{name:'Save as disabled'})).toBeEnabled());await userEvent.click(screen.getByRole('button',{name:'Save as disabled'}));
    expect(await screen.findByText(/Confirmed status: UNKNOWN/)).toBeInTheDocument();expect(writes).toHaveLength(1);
    expect(mock.mock.calls.some(c=>String(c[0]).includes('/probe'))).toBe(false);
    expect(screen.queryByRole('button',{name:/^Enable /})).not.toBeInTheDocument();
  });
  it('pré-seleciona um IPv4 e envia uma única operação de adicionar e ativar', async () => {
    const writes: string[] = [];
    let current: typeof check | undefined;
    http((url, options) => {
      if (options.method === 'POST') {
        writes.push(url.pathname);
        expect(url.pathname).toMatch(/\/checks\/add$/);
        expect(JSON.parse(String(options.body))).toEqual({
          identifier_id: identifier.id, namespace:'lab', port:22, interval_seconds:60, timeout_ms:3000, activate:true,
        });
        current = {...check,enabled:true,row_version:2,operational_condition:'ready'};
        return json(current,201);
      }
      return json(page(current?[current]:[]));
    }, [...editor,'monitoring_operator']);
    renderApp('/inventory/'+resource.id);
    expect(screen.queryByLabelText('IPv4 association')).not.toBeInTheDocument();
    await openForm();
    expect(screen.getByLabelText('IPv4 association')).toHaveValue(identifier.id);
    expect(await screen.findByText('10.42.0.9:22')).toBeVisible();
    await userEvent.click(screen.getByText('Advanced options'));
    expect(screen.getByLabelText('Interval (s)')).toHaveValue(60);
    expect(screen.getByLabelText('Timeout (ms)')).toHaveValue(3000);
    const activate = screen.getByRole('button',{name:'Add and enable'});
    await waitFor(()=>expect(activate).toBeEnabled());
    await userEvent.click(activate);
    await screen.findByRole('button',{name:'Disable 10.42.0.9:22'});
    expect(writes).toHaveLength(1);
  });

  it.each(['inline','identificadores'])('regista IPv4 em %s e lê a primeira execução sem sair da ficha', async where => {
    vi.useFakeTimers();
    try {
      let saved=false;
      let enabled=false;
      let firstResult=false;
      let reads=0;
      const writes:string[]=[];
      const tick=(ms:number)=>act(async()=>{await vi.advanceTimersByTimeAsync(ms);});
      mockHttp((url,options)=>{
        const method=options.method??'GET';
        if(url.pathname.endsWith('/auth/me'))return json({user:{...user,roles:[...editor,'monitoring_operator']}});
        if(url.pathname.endsWith('/auth/csrf'))return json({csrf_token:'monitoring-csrf'});
        if(url.pathname.endsWith('/inventory/resources/'+resource.id))return json({...resource,row_version:saved?2:1});
        if(url.pathname.endsWith('/identifiers')){
          if(method==='POST'){
            writes.push('registre');
            expect(JSON.parse(String(options.body))).toMatchObject({
              identifier_value:identifier.normalized_value,namespace:'lab',row_version:1,
            });
            saved=true;
            return json({identifier,resource_row_version:2,changed:true},201);
          }
          return json({...page(saved?[identifier]:[]),resource_row_version:saved?2:1});
        }
        if(url.pathname.endsWith('/history'))return json({resource_id:resource.id,...page()});
        if(url.pathname.endsWith('/target-authorization')){
          expect(saved).toBe(true);
          return json({state:'authorization_required',port:22});
        }
        const current={...check,enabled:true,operational_condition:'ready',
          last_result:firstResult?{technical_code:'connected',completed_at:'2026-11-26T12:00:15Z'}:null};
        if(url.pathname.endsWith('/checks/add')&&method==='POST'){
          writes.push('ativar');
          expect(JSON.parse(String(options.body))).toMatchObject({identifier_id:identifier.id,activate:true});
          enabled=true;
          return json(current,201);
        }
        expect(url.pathname.endsWith('/checks')).toBe(true);
        reads+=1;
        return json({...page(enabled?[current]:[]),service:{
          state:'leader_present',network_paused:false,observed_at:'2026-11-26T12:00:00Z',
        }});
      });

      renderApp('/inventory/'+resource.id);
      await tick(0);
      fireEvent.click(screen.getByRole('button',{name:'Add TCP check'}));
      await tick(0);
      const add=screen.getByRole('group',{name:'New TCP check'});
      expect(within(add).getByLabelText('IPv4 association')).toBeDisabled();
      expect(within(add).getByRole('button',{name:'Add and enable'})).toBeDisabled();

      const registrar=within(screen.getByRole('region',{
        name:where==='inline'?'Register IPv4 for the check':'Identifiers',
      }));
      fireEvent.change(registrar.getByLabelText('IPv4 address'),{target:{value:identifier.normalized_value}});
      fireEvent.change(registrar.getByLabelText('Logical namespace'),{target:{value:'lab'}});
      const register=registrar.getByRole('button',{name:where==='inline'?'Register IPv4':'Add IPv4'});
      expect(register).toBeEnabled();
      fireEvent.click(register);
      await tick(0);
      expect(within(add).getByLabelText('IPv4 association')).toHaveValue(identifier.id);
      expect(within(add).getByText('10.42.0.9:22')).toBeVisible();
      expect(writes).toEqual(['registre']);

      fireEvent.click(within(add).getByRole('button',{name:'Add and enable'}));
      await tick(0);
      const article=within(screen.getByRole('article',{name:'Check 10.42.0.9:22'}));
      expect(article.getByText('Waiting for the first check')).toBeVisible();
      expect(writes).toEqual(['registre','ativar']);
      firstResult=true;
      await tick(15_000);
      expect(article.queryByText('Waiting for the first check')).not.toBeInTheDocument();
      expect(article.getByText(/Last result reason: Connection established/)).toBeVisible();
      const lastRead=reads;
      await tick(15_000);
      expect(reads).toBe(lastRead);
    } finally { vi.useRealTimers(); }
  });

  it('mostra o motivo junto ao check e deixa de consultar ao detetar um bloqueio', async () => {
    vi.useFakeTimers();
    try {
      let reads=0;
      let blocked=false;
      const tick=(ms:number)=>act(async()=>{await vi.advanceTimersByTimeAsync(ms);});
      http(()=>{
        reads+=1;
        return json({...page([{...check,enabled:true,operational_condition:blocked?'blocked_controller':'ready'}]),
          service:{state:blocked?'inactive':'leader_present',network_paused:false,observed_at:'2026-11-26T12:00:00Z'}});
      },['inventory_reader','monitoring_reader']);
      renderApp('/inventory/'+resource.id);
      await tick(0);
      expect(screen.getByText('Waiting for the first check')).toBeVisible();
      blocked=true;
      await tick(15_000);
      const article=within(screen.getByRole('article',{name:'Check 10.42.0.9:22'}));
      expect(article.getByText(/The Monitoring worker is stopped or has no leader/)).toBeVisible();
      await tick(15_000);
      expect(reads).toBe(2);
    } finally { vi.useRealTimers(); }
  });

  it('confirma uma porta nova e mantém o formulário aberto se a firewall falhar', async () => {
    const attempts: unknown[] = [];
    const cbs = { ...identifier, identifier_value: '10.10.77.225', normalized_value: '10.10.77.225', namespace: 'staging' };
    const saved = { ...check, namespace: 'staging', ipv4: cbs.normalized_value, port: 8501,
      enabled: true, operational_condition: 'ready' };
    http((url, options) => {
      if (url.pathname.endsWith('/checks/add')) {
        attempts.push(JSON.parse(String(options.body)));
        return attempts.length === 1 ? failure(503, 'monitoring_scope_firewall_diverged') : json(saved, 201);
      }
      return json(page(attempts.length > 1 ? [saved] : []));
    }, [...editor, 'monitoring_operator', 'security_admin'], [cbs], url =>
      json({ state: 'port_authorization_required', port: Number(url.searchParams.get('port')), reason: 'port' }));
    renderApp('/inventory/' + resource.id);
    const actor = userEvent.setup();
    await actor.click(await screen.findByRole('button', { name: 'Add TCP check' }));
    await screen.findByRole('option', { name: '10.10.77.225 · staging' });
    const port = screen.getByLabelText('TCP port');
    await actor.clear(port);
    await actor.type(port, '8501');
    const confirm = await screen.findByRole('button', { name: 'Authorize and enable' });
    await actor.click(confirm);
    expect(await screen.findByRole('alert')).toHaveTextContent('The check was not enabled.');
    expect(screen.queryByRole('button', { name: 'Disable 10.10.77.225:8501' })).toBeNull();
    await waitFor(() => expect(confirm).toBeEnabled());
    await actor.click(confirm);
    expect(await screen.findByRole('button', { name: 'Disable 10.10.77.225:8501' })).toBeVisible();
    expect(attempts).toEqual(Array(2).fill({
      identifier_id: cbs.id, namespace: 'staging', port: 8501, interval_seconds: 60,
      timeout_ms: 3000, activate: true, authorize_port: true,
    }));
  });

  it('pede a escolha entre vários IPv4 e bloqueia os dois botões fora do âmbito', async () => {
    const other = {...identifier,id:'aa433f62-e507-4cfa-9ca3-0fc9d9b48c05',normalized_value:'10.42.1.9'};
    http((_url,options)=>{
      expect(options.method).not.toBe('POST');
      return json(page());
    }, [...editor,'monitoring_operator','security_admin'],[identifier,other],url=>
      json(url.searchParams.get('identifier_id')===other.id
        ? {state:'outside_scope',port:22,reason:'network'} : {state:'authorization_required',port:22}));
    renderApp('/inventory/'+resource.id);
    await openForm();
    expect(screen.getByLabelText('IPv4 association')).toHaveValue('');
    await userEvent.selectOptions(screen.getByLabelText('IPv4 association'),other.id);
    expect(await screen.findByText(/This IPv4 address is outside the controller’s Monitoring scope/)).toBeVisible();
    expect(screen.getByRole('button',{name:'Save as disabled'})).toBeDisabled();
    expect(screen.getByRole('button',{name:'Add and enable'})).toBeDisabled();
    expect(screen.getByRole('link',{name:'Monitoring scope by network and port'}))
      .toHaveAttribute('href','/admin?namespace=lab#monitoring-scope');
    await userEvent.selectOptions(screen.getByLabelText('IPv4 association'),identifier.id);
    await waitFor(()=>expect(screen.getByRole('button',{name:'Add and enable'})).toBeEnabled());
  });

  it.each(['inventory_editor','monitoring_editor','monitoring_operator'])('não assume leitura a partir de %s',async role=>{
    let reads=0;http(()=>{reads++;return json(page());},[role]);renderApp('/inventory/'+resource.id);
    await screen.findByRole('heading',{name:resource.display_name});expect(screen.queryByRole('heading',{name:'Availability'})).not.toBeInTheDocument();expect(reads).toBe(0);
  });
  it('reader consulta sem comandos e operator habilita com versão sem formulário',async()=>{
    let writes=0;http((_url,options)=>{
      if(options.method==='POST'){writes++;expect(options.headers).toMatchObject({'If-Match':'"mon-check:'+check.id+':1"'});expect(JSON.parse(String(options.body))).toEqual({});return json({...check,enabled:true,row_version:2});}
      return json(page([check]));
    },['inventory_editor','monitoring_reader','monitoring_operator']);
    renderApp('/inventory/'+resource.id);await userEvent.click(await screen.findByRole('button',{name:'Enable 10.42.0.9:22'}));await waitFor(()=>expect(writes).toBe(1));
    expect(screen.queryByLabelText('TCP port')).not.toBeInTheDocument();
  });
  it('permite a um operador autorizar sem conceder criação de checks', async () => {
    http(url => url.pathname.endsWith('/target-authorization')
      ? json({ state: 'authorization_required', port: 22 }) : json(page()),
    ['inventory_editor', 'monitoring_reader', 'monitoring_operator']);
    renderApp('/inventory/' + resource.id);
    await userEvent.click(await screen.findByRole('button', { name: 'Authorize a TCP target' }));
    await screen.findByRole('option', { name: '10.42.0.9 · lab' });
    await userEvent.selectOptions(screen.getByLabelText('IPv4 association'), identifier.id);
    expect(await screen.findByRole('button', { name: 'Authorize 10.42.0.9:22' })).toBeVisible();
    expect(screen.queryByRole('button', { name: 'Save as disabled' })).not.toBeInTheDocument();
  });

  it('reader não tem edição nem habilitação',async()=>{
    http(()=>json(page([check])),['inventory_reader','monitoring_reader']);renderApp('/inventory/'+resource.id);
    await screen.findByRole('heading',{name:'Availability'});await screen.findByText(/Confirmed status: UNKNOWN/);
    expect(screen.queryByRole('button',{name:/^Enable /})).not.toBeInTheDocument();expect(screen.queryByLabelText('TCP port')).not.toBeInTheDocument();
  });
  it.each([
    ['unknown','never_observed','ready','UNKNOWN'],['up','fresh','ready','UP'],['down','fresh','ready','DOWN'],
    ['up','stale','ready','STALE'],['up','fresh','disabled','Disabled'],['up','fresh','blocked_resource','Blocked']
  ])('distingue estado %s / %s / %s',async(state,freshness,operational,effective)=>{
    http(()=>json(page([{...check,confirmed_state:state,freshness,operational_condition:operational,enabled:operational!=='disabled'}])),['inventory_reader','monitoring_reader']);
    renderApp('/inventory/'+resource.id);expect(await screen.findByText(new RegExp('Effective status: '+effective))).toBeInTheDocument();
  });
  it.each([['up', 'Available'], ['down', 'Unavailable']])('mostra o círculo %s na ficha', async (state, label) => {
    http(() => json(page([{ ...check, enabled: true, operational_condition: 'ready',
      effective_state: state, confirmed_state: state, freshness: 'fresh',
      last_result: { completed_at: '2026-12-03T17:42:00Z' } }])), ['inventory_reader', 'monitoring_reader']);
    renderApp('/inventory/' + resource.id);
    expect(await screen.findByText(label, { selector: '.availability-indicator' })).toHaveAttribute('data-tone', state);
  });

  it('mostra o círculo cinzento na ficha sem checks', async () => {
    http(() => json(page()), ['inventory_reader', 'monitoring_reader']);
    renderApp('/inventory/' + resource.id);
    expect(await within(await screen.findByRole('region',{name:'Availability'})).findByText('No checks configured.')).toHaveAttribute('data-tone','neutral');
  });

  it.each(['timeout','503'])('preserva rascunho após %s e consulta sem repetir POST',async kind=>{
    let writes=0;http((_url,options)=>{
      if(options.method==='POST'){writes++;if(kind==='timeout')throw new TypeError('simulated timeout');return failure(503,'monitoring_unavailable');}
      return json(page());
    });renderApp('/inventory/'+resource.id);await openForm();await userEvent.clear(screen.getByLabelText('TCP port'));await userEvent.type(screen.getByLabelText('TCP port'),'443');
    await waitFor(()=>expect(screen.getByRole('button',{name:'Save as disabled'})).toBeEnabled());await userEvent.click(screen.getByRole('button',{name:'Save as disabled'}));
    await userEvent.click(await screen.findByRole('button',{name:'Check current availability'}));
    await waitFor(()=>expect(screen.getByRole('button',{name:'Save as disabled'})).toBeEnabled());
    expect(screen.getByLabelText('TCP port')).toHaveValue(443);expect(screen.getByLabelText('IPv4 association')).toHaveValue(check.identifier_id);expect(writes).toBe(1);
  });
  it('edição usa PATCH e versão atual sem habilitação implícita',async()=>{
    let writes=0;http((_url,options)=>{if(options.method==='PATCH'){writes++;expect(options.headers).toMatchObject({'If-Match':'"mon-check:'+check.id+':1"'});expect(JSON.parse(String(options.body))).not.toHaveProperty('enabled');return json({...check,row_version:2});}return json(page([check]));});
    renderApp('/inventory/'+resource.id);await userEvent.click(await screen.findByRole('button',{name:'Edit 10.42.0.9:22'}));await userEvent.click(screen.getByRole('button',{name:'Save configuration'}));await waitFor(()=>expect(writes).toBe(1));
  });
  it('histórico apresenta resultados e transições sem operações de rede',async()=>{
    http(url=>{
      if(url.pathname.endsWith('/results'))return json(page([{id:'result',check_id:check.id,technical_code:'refused',completed_at:'2026-11-19T00:00:00Z'}]));
      if(url.pathname.endsWith('/transitions'))return json(page([{id:'transition',check_id:check.id,before_state:'unknown',after_state:'down',occurred_at:'2026-11-19T00:00:00Z'}]));
      return json(page([check]));
    });renderApp('/inventory/'+resource.id);await userEvent.click(await screen.findByRole('button',{name:'History 10.42.0.9:22'}));expect(await screen.findByText(/Connection refused/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button',{name:'Transitions'}));expect(await screen.findByText(/UNKNOWN → DOWN/)).toBeInTheDocument();
  });
  it('mudar recurso elimina o rascunho anterior',async()=>{
    http(_url=>json(page([])));const other='272b1a76-a172-4314-a4fe-eef7b706bff3';
    const view=(rid:string)=><MemoryRouter><SessionProvider><ResourceAvailabilitySection resourceId={rid} archived={false}/></SessionProvider></MemoryRouter>;
    const rendered=render(view(resource.id));await openForm();await userEvent.clear(screen.getByLabelText('TCP port'));await userEvent.type(screen.getByLabelText('TCP port'),'443');
    rendered.rerender(view(other));await screen.findByRole('button',{name:'Add TCP check'});expect(screen.queryByLabelText('TCP port')).not.toBeInTheDocument();
  });
});

describe('MON-FUNC-01 — estado do serviço',()=>{
  const service={state:'inactive',network_paused:false,observed_at:'2026-11-20T15:00:00Z'};
  it('mostra Monitoring inativo mesmo sem checks e atualiza apenas por GET',async()=>{
    const requests:RequestInit[]=[];
    http((_url,options)=>{requests.push(options);return json({...page(),service});},['inventory_reader','monitoring_reader']);
    renderApp('/inventory/'+resource.id);
    expect(await screen.findByText(/The Monitoring service is inactive/)).toBeInTheDocument();
    expect(within(await screen.findByRole('region',{name:'Availability'})).getByText('No checks configured.')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button',{name:'Refresh availability'}));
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
    await userEvent.click(await screen.findByRole('button',{name:'Enable 10.42.0.9:22'}));
    expect(await screen.findByRole('button',{name:'Disable 10.42.0.9:22'})).toBeInTheDocument();
    expect(screen.getByText(/The Monitoring service is inactive/)).toBeInTheDocument();
    expect(writes).toBe(1);
  });
  it('distingue presença de líder de READY e mostra pausa de rede',async()=>{
    http(()=>json({...page([check]),service:{...service,state:'leader_present',network_paused:true}}),['inventory_reader','monitoring_reader']);
    renderApp('/inventory/'+resource.id);
    expect(await screen.findByText(/Monitoring has an active leader/)).toBeInTheDocument();
    expect(screen.getByText(/paused network operations/)).toBeInTheDocument();
    expect(screen.queryByText(/The Monitoring service is inactive/)).not.toBeInTheDocument();
  });
  it('API anterior sem observabilidade não prova serviço ativo ou inativo',async()=>{
    http(()=>json(page([check])),['inventory_reader','monitoring_reader']);
    renderApp('/inventory/'+resource.id);
    expect(await screen.findByText(/Overall Monitoring status is unknown/)).toBeInTheDocument();
  });
  it('resposta de serviço inválida falha sem apresentar disponibilidade inventada',async()=>{
    http(()=>json({...page([check]),service:{...service,state:'READY'}}),['inventory_reader','monitoring_reader']);
    renderApp('/inventory/'+resource.id);
    expect(await screen.findByRole('button',{name:'Try again'})).toBeInTheDocument();
    expect(screen.queryByText(/Monitoring has an active leader/)).not.toBeInTheDocument();
  });
  it('mostra última verificação técnica separada da última observação válida',async()=>{
    http(()=>json({...page([{...check,last_result:{technical_code:'local_error',completed_at:'2026-11-20T14:00:00Z'},last_observation_at:null}]),service}),['inventory_reader','monitoring_reader']);
    renderApp('/inventory/'+resource.id);
    expect(await screen.findByText(/Last check:.*20/)).toHaveTextContent('Last valid observation: Unavailable');
    expect(screen.getByText(/Last result reason: Local error/)).toBeInTheDocument();
  });
});
