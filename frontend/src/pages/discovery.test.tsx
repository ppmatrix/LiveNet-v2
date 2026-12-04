import { screen,waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe,it,expect } from 'vitest';
import { emptyDiscoveryHistory,mockHttp,json,failure,resource,user } from '../test/http';
import type { Handler } from '../test/http';
import { renderApp } from '../test/renderApp';
import type { DiscoveryConfig } from '../api/discovery';
const config:DiscoveryConfig={enabled:true,operational:{state:'READY',reason:null},policy:{networks:['10.42.0.0/24'],ports:[22,443],max_targets:254,concurrency:2,target_timeout:.2,job_timeout:60,max_jobs:2}};
const observation={id:'710818f5-07aa-4ae0-b198-ed5fa53277ac',ip:'10.42.0.5',hostname:null,outcome:'responded',observed_at:'2026-11-08T12:00:00Z',evidence:{method:'tcp_connect',ports:[{port:22,result:'refused'}]},decision:null};
const job={id:'aa47bc28-853d-41c0-9596-c02cbce6ebce',target:'10.42.0.5/32',status:'completed',total:1,processed:1,observations:[observation]};
const candidate={...observation,possible_matches:[],matches_truncated:false,previous_observations:[]};
function http(handler:Handler,editor=true,configuration=config) {
  return mockHttp((url,options)=>{
    if(url.pathname.endsWith('/auth/me'))return json({user:{...user,roles:editor?['inventory_editor']:['inventory_reader']}});
    if(url.pathname.endsWith('/auth/csrf'))return json({csrf_token:'discovery-test-csrf'});
    if(url.pathname.endsWith('/discovery/config'))return json(configuration);
    if(url.pathname.includes('/discovery/resources/')&&url.pathname.endsWith('/history'))return emptyDiscoveryHistory(url);
    return handler(url,options);
  });
}
describe('Descoberta manual',()=>{
  it('liga rede, execução, revisão e recurso sem inventar nome ou tipo',async()=>{
    const writes:RequestInit[]=[];let saved={...resource};
    http((url,options)=>{
      if(options.method==='POST') {
        writes.push(options);expect(options.headers).toMatchObject({'X-CSRF-Token':'discovery-test-csrf'});
        if(url.pathname.endsWith('/jobs')){
          expect(JSON.parse(String(options.body))).toEqual({network:'10.42.0.0/24',target:'10.42.0.4 - 10.42.0.5'});
          return json({...job,total:2,processed:2},202);
        }
        const data=JSON.parse(String(options.body));expect(data.mode).toBe('create');expect(data.confirm_distinct).toBe(false);
        saved={...resource,...data.resource};return json({resource:saved,already_decided:false});
      }
      if(url.pathname.endsWith('/discovery/jobs'))return json({items:[]});
      if(url.pathname.includes('/discovery/jobs/'))return json({...job,total:2,processed:2});
      if(url.pathname.includes('/discovery/candidates/'))return json(candidate);
      return json(saved);
    });
    renderApp('/discovery');
    await userEvent.selectOptions(await screen.findByLabelText('Âmbito da execução'),'range');
    await userEvent.type(screen.getByLabelText('Intervalo início-fim'),'10.42.0.4 - 10.42.0.5');
    expect(screen.getByText(/timeout por ligação 0\.2s/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button',{name:'Iniciar descoberta'}));
    expect(await screen.findByRole('progressbar')).toHaveAttribute('value','2');
    await userEvent.click(await screen.findByRole('link',{name:'Rever candidato'}));
    expect(await screen.findByText('Nome: não obtido. Tipo: não determinado.')).toBeInTheDocument();
    expect(screen.getByLabelText('Nome')).toHaveValue('');expect(screen.getByLabelText('Tipo de recurso')).toHaveValue('');
    await userEvent.type(screen.getByLabelText('Nome'),'Máquina revista');
    await userEvent.click(screen.getByRole('button',{name:'Guardar recurso'}));
    expect(await screen.findByRole('alert')).toHaveTextContent('Selecione o tipo');expect(writes).toHaveLength(1);
    await userEvent.selectOptions(screen.getByLabelText('Tipo de recurso'),'service');
    await userEvent.click(screen.getByRole('button',{name:'Guardar recurso'}));
    await screen.findByRole('heading',{name:'Máquina revista'});expect(writes).toHaveLength(2);
    expect(JSON.parse(String(writes[1]!.body)).resource).not.toHaveProperty('credentials');
  });
  it('envia a rede inteira como um único pedido e mostra as portas da rede escolhida',async()=>{
    http((url,options)=>{
      if(options.method==='POST'){
        expect(JSON.parse(String(options.body))).toEqual({network:'10.42.0.0/24',target:'10.42.0.0/24'});
        return json({...job,total:254,processed:0},202);
      }
      return url.pathname.endsWith('/jobs')?json({items:[]}):json({...job,total:254,processed:254});
    },true,{...config,policy:{...config.policy!,networks:['10.43.0.0/24','10.42.0.0/24'],
      network_ports:{'10.43.0.0/24':[22],'10.42.0.0/24':[443]},max_targets:254,job_timeout:60},
      whole_network:{'10.43.0.0/24':{targets:254,connection_seconds:25.4},
        '10.42.0.0/24':{targets:254,connection_seconds:25.4}}});
    renderApp('/discovery');
    const networks=await screen.findByLabelText('Rede IPv4 autorizada');
    expect(networks).toHaveValue('10.43.0.0/24');
    expect(screen.getByText('Portas autorizadas nesta rede: TCP 22.')).toBeVisible();
    await userEvent.selectOptions(networks,'10.42.0.0/24');
    expect(screen.getByText('Portas autorizadas nesta rede: TCP 443.')).toBeVisible();
    await userEvent.click(screen.getByRole('button',{name:'Iniciar descoberta'}));
    const progress=await screen.findByRole('progressbar');
    expect(progress).toHaveAttribute('max','254');
    expect(progress).toHaveAttribute('value','254');
  });
  const shortDeadline = {
    ...config, policy:{...config.policy!,max_targets:254,concurrency:3,target_timeout:1,job_timeout:15},
  };

  it.each([true,false])('bloqueia a rede inteira com prazo insuficiente (estimativa da API: %s)',async(reported)=>{
    const mock=http(()=>json({items:[]}),true,{
      ...shortDeadline,
      ...(reported ? {whole_network:{'10.42.0.0/24':{targets:254,connection_seconds:170}}} : {}),
    });
    renderApp('/discovery');
    expect(await screen.findByText(/254 alvos · até 170 s/)).toBeVisible();
    expect(screen.getByRole('alert')).toHaveTextContent('O prazo global é insuficiente');
    const start=screen.getByRole('button',{name:'Iniciar descoberta'});
    expect(start).toBeDisabled();
    await userEvent.click(start);
    expect(mock.mock.calls.some(([, options])=>options?.method==='POST')).toBe(false);
    await userEvent.selectOptions(screen.getByLabelText('Âmbito da execução'),'range');
    expect(start).toBeEnabled();
  });

  it('explica a recusa da API e atualiza os limites antes de permitir outro pedido',async()=>{
    let writes=0, reads=0;
    const mock=mockHttp((url,options)=>{
      if(url.pathname.endsWith('/auth/me'))return json({user:{...user,roles:['inventory_editor']}});
      if(url.pathname.endsWith('/auth/csrf'))return json({csrf_token:'discovery-test-csrf'});
      if(url.pathname.endsWith('/discovery/config')){
        reads++;
        return json(reads===1 ? {...shortDeadline,policy:{...shortDeadline.policy,job_timeout:300}} : shortDeadline);
      }
      if(options.method==='POST'){
        writes++;
        return failure(400,'discovery_job_timeout_too_short');
      }
      return json({items:[]});
    });
    renderApp('/discovery');
    const start=await screen.findByRole('button',{name:'Iniciar descoberta'});
    expect(start).toBeEnabled();
    await userEvent.click(start);
    expect(await screen.findByRole('alert')).toHaveTextContent('O prazo global é insuficiente');
    expect(screen.getByRole('button',{name:'Iniciar descoberta'})).toBeDisabled();
    expect(screen.getByText(/execução até 15s/)).toBeVisible();
    expect(writes).toBe(1);
    expect(mock.mock.calls.filter(([url])=>String(url).endsWith('/discovery/config'))).toHaveLength(2);
  });

  it('mostra os limites guardados na execução mesmo após alteração da configuração',async()=>{
    http(()=>json({...job,policy:{...config.policy,job_timeout:15,target_timeout:3,concurrency:1}}));
    renderApp('/discovery/jobs/'+job.id);
    expect(await screen.findByText(/Prazo global: 15 s · Timeout por ligação: 3 s/)).toHaveTextContent('Concorrência: 1');
  });

  it.each([
    ['discovery_out_of_scope','fora da rede autorizada'],
    ['discovery_invalid_range','intervalo IPv4 válido'],
    ['discovery_target_limit','excede o limite de alvos'],
  ])('preserva alvos após recusa %s do servidor',async(code,message)=>{
    let writes=0;
    http((_,options)=>{if(options.method==='POST'){writes++;return failure(400,code);}return json({items:[]});});
    renderApp('/discovery');
    await userEvent.selectOptions(await screen.findByLabelText('Âmbito da execução'),'range');
    await userEvent.type(screen.getByLabelText('Intervalo início-fim'),'8.8.8.8 - 8.8.8.10');
    await userEvent.click(screen.getByRole('button',{name:'Iniciar descoberta'}));
    expect(await screen.findByRole('alert')).toHaveTextContent(message);
    expect(screen.getByLabelText('Intervalo início-fim')).toHaveValue('8.8.8.8 - 8.8.8.10');expect(writes).toBe(1);
  });
  it('cancela a execução e mostra o estado devolvido pelo servidor',async()=>{
    let cancelled=false;let writes=0;
    http((_,options)=>{if(options.method==='POST'){writes++;cancelled=true;}return json({...job,status:cancelled?'cancelled':'running',processed:0,observations:[]});});
    renderApp('/discovery/jobs/'+job.id);
    await userEvent.click(await screen.findByRole('button',{name:'Cancelar descoberta'}));
    await waitFor(()=>expect(screen.getByRole('status')).toHaveTextContent('Cancelada'));
    expect(screen.queryByRole('button',{name:'Cancelar descoberta'})).not.toBeInTheDocument();expect(writes).toBe(1);
  });
  it('associa manualmente uma possível correspondência sem reativar',async()=>{
    let decision:unknown;
    http((url,options)=>{
      if(options.method==='POST'){decision=JSON.parse(String(options.body));return json({resource:{...resource,administrative_state:'archived'},already_decided:false});}
      if(url.pathname.includes('/discovery/'))return json({...candidate,possible_matches:[{id:resource.id,display_name:resource.display_name,administrative_state:'archived'}]});
      return json({...resource,administrative_state:'archived'});
    });
    renderApp('/discovery/candidates/'+candidate.id);await screen.findByRole('heading',{name:'Rever candidato'});
    expect(screen.queryByRole('button',{name:'Guardar recurso'})).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole('button',{name:'Associar a '+resource.display_name}));
    await screen.findByRole('heading',{name:resource.display_name});expect(decision).toEqual({mode:'associate',resource_id:resource.id});
    expect(screen.queryByRole('link',{name:'Editar'})).not.toBeInTheDocument();
  });
  it('não oferece adição para candidato já decidido ou reader',async()=>{
    const mock=http(()=>json({...candidate,decision:{mode:'create',resource_id:resource.id,decided_at:'2026-11-08T12:00:00Z'}}),false);
    renderApp('/discovery/candidates/'+candidate.id);
    expect(await screen.findByRole('link',{name:'Consultar recurso consolidado'})).toHaveAttribute('href','/inventory/'+resource.id);
    expect(screen.queryByLabelText('Nome')).not.toBeInTheDocument();expect(mock.mock.calls.every(call=>call[1]?.method==='GET')).toBe(true);
  });
  it('não inicia rede sem configuração administrativa',async()=>{
    const mock=mockHttp(url=>url.pathname.endsWith('/auth/me')?json({user}):url.pathname.endsWith('/auth/csrf')?json({csrf_token:'test-csrf'}):json({enabled:false,policy:null}));
    renderApp('/discovery');expect(await screen.findByRole('alert')).toHaveTextContent('redes autorizadas');
    expect(screen.queryByRole('button',{name:'Iniciar descoberta'})).not.toBeInTheDocument();expect(mock.mock.calls.every(call=>call[1]?.method==='GET')).toBe(true);
  });
  it.each(['STARTING','BLOCKED'])('configurada mas %s não admite scans e conserva histórico',async(state)=>{
    const mock=mockHttp(url=>{
      if(url.pathname.endsWith('/auth/me'))return json({user:{...user,roles:['inventory_editor']}});
      if(url.pathname.endsWith('/auth/csrf'))return json({csrf_token:'test-csrf'});
      if(url.pathname.endsWith('/discovery/config'))return json({...config,operational:{state,reason:state==='STARTING'?'initializing':'recovery_required'}});
      return json({items:[job]});
    });
    renderApp('/discovery');
    expect(await screen.findByRole('button',{name:'Iniciar descoberta'})).toBeDisabled();
    expect(screen.getByLabelText('Rede IPv4 autorizada')).toBeDisabled();
    expect(screen.getByRole('status')).toHaveTextContent(state==='STARTING'?'a inicializar':'bloqueada');
    expect(screen.getByRole('link',{name:job.target})).toHaveAttribute('href','/discovery/jobs/'+job.id);
    await userEvent.click(screen.getByRole('button',{name:'Iniciar descoberta'}));
    expect(mock.mock.calls.every(call=>call[1]?.method==='GET')).toBe(true);
  });
  it('um backend anterior sem prontidão explícita é tratado de forma conservadora',async()=>{
    mockHttp(url=>{
      if(url.pathname.endsWith('/auth/me'))return json({user:{...user,roles:['inventory_editor']}});
      if(url.pathname.endsWith('/auth/csrf'))return json({csrf_token:'test-csrf'});
      return url.pathname.endsWith('/discovery/config')?json({enabled:true,policy:config.policy}):json({items:[job]});
    });
    renderApp('/discovery');
    expect(await screen.findByRole('button',{name:'Iniciar descoberta'})).toBeDisabled();
    expect(screen.getByRole('status')).toHaveTextContent('bloqueada');
  });
  it('503 atualiza a prontidão por GET sem repetir o POST',async()=>{
    let blocked=false;let writes=0;
    mockHttp((url,options)=>{
      if(url.pathname.endsWith('/auth/me'))return json({user:{...user,roles:['inventory_editor']}});
      if(url.pathname.endsWith('/auth/csrf'))return json({csrf_token:'test-csrf'});
      if(url.pathname.endsWith('/discovery/config'))return json({...config,operational:{state:blocked?'BLOCKED':'READY',reason:blocked?'recovery_required':null}});
      if(options.method==='POST'){blocked=true;writes++;return failure(503,'discovery_not_ready');}
      return json({items:[]});
    });
    renderApp('/discovery');
    await screen.findByLabelText('Rede IPv4 autorizada');
    await userEvent.click(screen.getByRole('button',{name:'Iniciar descoberta'}));
    await screen.findByText('É necessária recuperação administrativa antes de iniciar outra descoberta.');
    expect(screen.getByRole('button',{name:'Iniciar descoberta'})).toBeDisabled();
    expect(writes).toBe(1);
  });
});
