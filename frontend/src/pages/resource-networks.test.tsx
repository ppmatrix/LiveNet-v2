import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { renderApp } from '../test/renderApp';
import { emptyDiscoveryHistory, failure, json, mockHttp, page, resource, user } from '../test/http';

const tensor = {...resource,id:'3029d2a4-4a63-4d79-a15a-ad332d695abe',display_name:'TensorCore',resource_type:'physical_host'};
const lan = {...resource,id:'79339873-651c-4118-b315-49397ec46ae8',display_name:'ppmatrix',resource_type:'network'};
const otherLan = {...lan,id:'4a06ba53-a0e3-48ae-b5e9-359aae693fb2',display_name:'Rede de gestão'};
const cluster = {...resource,id:'4eba705a-7329-4303-9ac7-dce716d9dd57',display_name:'Proxmox',resource_type:'cluster'};
const eceng = {...resource,id:'8a76539b-777e-4e31-b339-7e5df60291bb',display_name:'ecEng',resource_type:'container'};
const resources=[lan,otherLan,cluster,tensor,eceng];
const inventory='/api/v1/inventory/resources';

function setup({ connected=false, editor=true, monitoring=true }={}) {
  let link=connected?lan:undefined;
  const writes:unknown[]=[];
  mockHttp((url,options)=>{
    if(url.pathname.endsWith('/auth/me'))return json({user:{...user,roles:[
      editor?'inventory_editor':'inventory_reader',...(monitoring?['monitoring_reader']:[]),
    ]}});
    if(url.pathname.endsWith('/auth/csrf'))return json({csrf_token:'inventory-csrf'});
    if(url.pathname.endsWith('/monitoring/resource-availability')){
      expect(monitoring).toBe(true);
      const selected=url.searchParams.get('resource_id');
      return json({items:!selected||selected===eceng.id?[{resource_id:eceng.id,state:'up'}]:[]});
    }
    if(url.pathname.endsWith('/monitoring/checks'))return json(page([]));
    if(url.pathname.endsWith('/identifiers'))return json({...page([]),resource_row_version:1});
    if(url.pathname.endsWith('/history'))return emptyDiscoveryHistory(url);
    if(url.pathname.endsWith('/inventory/map'))return json({resources,edges:[
      {parent_id:lan.id,child_id:cluster.id,relation_type:'connected_to'},
      {parent_id:cluster.id,child_id:eceng.id,relation_type:'hosts'},
      ...(link?[{parent_id:link.id,child_id:tensor.id,relation_type:'connected_to'}]:[]),
    ]});
    if(url.pathname===inventory)return json(page(url.searchParams.get('resource_type')==='network'?[lan,otherLan]:resources));
    if(url.pathname===inventory+'/'+tensor.id+'/networks'){
      if(options.method==='PUT'){
        expect(options.headers).toMatchObject({'X-CSRF-Token':'inventory-csrf'});
        const data=JSON.parse(String(options.body));
        writes.push(data);
        link=[lan,otherLan].find(network=>network.id===data.network_id);
      }
      return json({items:link?[{id:link.id,display_name:link.display_name,editable:true}]:[]});
    }
    if(url.pathname.endsWith('/networks'))return json({items:[]});
    const selected=resources.find(item=>url.pathname===inventory+'/'+item.id);
    return selected?json(selected):failure(404,'not_found');
  });
  return writes;
}

async function panel() {
  return within(await screen.findByRole('region',{name:'Networks'}));
}

describe('Ligações à rede e disponibilidade na ficha',()=>{
  it('liga TensorCore a ppmatrix e mostra-o no Mapa ao lado do Proxmox',async()=>{
    const writes=setup();
    renderApp('/inventory/'+tensor.id);
    const section=await panel();
    await userEvent.click(await section.findByRole('button',{name:'Link to a network'}));
    await userEvent.selectOptions(await section.findByLabelText('Existing network'),await section.findByRole('option',{name:'ppmatrix'}));
    await userEvent.click(section.getByRole('button',{name:'Save network link'}));
    expect(await section.findByRole('link',{name:'ppmatrix'})).toHaveAttribute('href','/inventory/'+lan.id);
    expect(writes).toEqual([{network_id:lan.id}]);

    const title=(await screen.findByRole('heading',{name:'TensorCore',level:1})).closest('.resource-title')!;
    expect(await within(title as HTMLElement).findByText('No checks configured.')).toHaveAttribute('data-tone','neutral');
    await userEvent.click(screen.getByRole('link',{name:/Back to Inventory/}));
    await userEvent.click(within(screen.getByRole('main')).getByRole('link',{name:'Map'}));
    const lanBranch=within(await screen.findByRole('list',{name:'Relationships for ppmatrix'}));
    const node=lanBranch.getByRole('button',{name:'TensorCore'});
    const clusterNode=lanBranch.getByRole('button',{name:'Proxmox'});
    expect(node.closest('li')?.parentElement).toBe(clusterNode.closest('li')?.parentElement);
    expect(within(node).getByText('Connected to network')).toBeVisible();
    expect(await within(node).findByText('No checks configured.')).toHaveAttribute('data-tone','neutral');

    await userEvent.click(lanBranch.getByRole('button',{name:'Expand Proxmox'}));
    const ecengNode=lanBranch.getByRole('button',{name:'ecEng'});
    expect(await within(ecengNode).findByText('Available')).toHaveAttribute('data-tone','up');
    await userEvent.click(ecengNode);
    await userEvent.click(screen.getByRole('link',{name:'View details'}));
    const ecengTitle=(await screen.findByRole('heading',{name:'ecEng',level:1})).closest('.resource-title')!;
    expect(await within(ecengTitle as HTMLElement).findByText('Available')).toHaveAttribute('data-tone','up');
  });

  it('envia a ligação anterior ao trocar de rede e apresenta o vínculo guardado',async()=>{
    const writes=setup({connected:true});
    renderApp('/inventory/'+tensor.id);
    const section=await panel();
    await userEvent.click(await section.findByRole('button',{name:'Change link to ppmatrix'}));
    await userEvent.selectOptions(await section.findByLabelText('Existing network'),
      await section.findByRole('option',{name:'Rede de gestão'}));
    await userEvent.click(section.getByRole('button',{name:'Save network link'}));
    expect(await section.findByRole('link',{name:'Rede de gestão'})).toBeVisible();
    expect(section.queryByRole('link',{name:'ppmatrix'})).not.toBeInTheDocument();
    expect(writes).toEqual([{network_id:otherLan.id,replace_network_id:lan.id}]);
  });

  it('mostra a ligação em leitura com as ações reservadas ao editor',async()=>{
    setup({connected:true,editor:false,monitoring:false});
    renderApp('/inventory/'+tensor.id);
    const section=await panel();
    expect(await section.findByRole('link',{name:'ppmatrix'})).toBeVisible();
    expect(section.queryByRole('button',{name:'Link to a network'})).not.toBeInTheDocument();
    expect(section.queryByRole('button',{name:/Alterar ligação/})).not.toBeInTheDocument();
    expect(document.querySelector('.resource-title .availability-indicator')).toBeNull();
  });
});
